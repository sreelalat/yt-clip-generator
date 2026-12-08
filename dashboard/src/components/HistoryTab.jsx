import React, { useState, useEffect, useMemo } from 'react';
import { Loader2, Download, Film, FolderOpen, RotateCcw, Trash2, Activity } from 'lucide-react';
import { apiJson } from '../lib/api';
import { track } from '../lib/analytics';

// The signed-in user's saved video library (stored in R2). Private, signed links.
// Videos are grouped by project (job); re-openable projects get a "reopen"
// action that restores the whole job for further editing in the Clip Generator.
export default function HistoryTab({ onReopenProject, onRetryJob = null, onJobDeleted = null, onOpenActiveJob = null, currentJobId = null, clientActiveJobs = [], billingEnabled = false }) {
  const [videos, setVideos] = useState(null);
  const [projects, setProjects] = useState({});
  const [retryable, setRetryable] = useState([]);
  const [serverActive, setServerActive] = useState([]);
  const [reopening, setReopening] = useState(null);
  const [retryingId, setRetryingId] = useState(null);
  const [deletingId, setDeletingId] = useState(null);
  const [clearingFailed, setClearingFailed] = useState(false);
  const [confirmClearFailed, setConfirmClearFailed] = useState(false);
  const [reopenError, setReopenError] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    apiJson('/api/history')
      .then((d) => setVideos(d.videos || []))
      .catch(() => setError('Could not load your library.'));
    apiJson('/api/projects')
      .then((d) => {
        const map = {};
        for (const p of d.projects || []) map[p.job_id] = p;
        setProjects(map);
        setRetryable(Array.isArray(d.retryable) ? d.retryable : []);
        setServerActive(Array.isArray(d.active) ? d.active : []);
      })
      .catch(() => {});
  }, []);

  // Merge server-reported active jobs with any client-tracked background jobs.
  const activeJobs = useMemo(() => {
    const byId = new Map();
    for (const a of serverActive) {
      if (a?.job_id) byId.set(a.job_id, a);
    }
    for (const c of clientActiveJobs || []) {
      const id = c?.jobId || c?.job_id;
      if (!id) continue;
      if (!byId.has(id) && c.status === 'processing') {
        byId.set(id, {
          job_id: id,
          title: c.title || `Clip Job ${id.slice(0, 8)}`,
          status: 'processing',
          last_log: c.lastLog || '',
        });
      }
    }
    return [...byId.values()];
  }, [serverActive, clientActiveJobs]);

  // Group videos by job, preserving the newest-first order of /api/history.
  const groups = useMemo(() => {
    const byJob = new Map();
    for (const v of videos || []) {
      const key = v.job_id || v.id;
      if (!byJob.has(key)) byJob.set(key, []);
      byJob.get(key).push(v);
    }
    return [...byJob.entries()];
  }, [videos]);

  const handleReopen = async (jobId) => {
    if (!onReopenProject || reopening) return;
    setReopening(jobId);
    setReopenError('');
    try {
      await onReopenProject(jobId);
      track('ProjectReopened');
    } catch (e) {
      setReopenError('Could not reopen this project. Please try again.');
      setReopening(null);
    }
  };

  const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : '');
  const fmtSize = (bytes) => {
    if (!Number.isFinite(bytes) || bytes <= 0) return '';
    if (bytes >= 1024 ** 3) return `${(bytes / (1024 ** 3)).toFixed(1)} GB`;
    return `${Math.max(1, Math.round(bytes / (1024 ** 2)))} MB`;
  };

  const handleDeleteJob = async (targetJobId) => {
    if (deletingId || clearingFailed) return;
    setDeletingId(targetJobId);
    setReopenError('');
    try {
      await apiJson(`/api/jobs/${encodeURIComponent(targetJobId)}`, { method: 'DELETE' });
      setRetryable((prev) => prev.filter((item) => item.job_id !== targetJobId));
      setVideos((prev) => (prev ? prev.filter((v) => v.job_id !== targetJobId) : prev));
      setProjects((prev) => {
        const next = { ...prev };
        delete next[targetJobId];
        return next;
      });
      onJobDeleted?.(targetJobId);
    } catch (e) {
      setReopenError(e?.message || 'Could not delete this project.');
    } finally {
      setDeletingId(null);
    }
  };

  const handleClearAllFailed = async () => {
    if (clearingFailed || !retryable.length) return;
    setClearingFailed(true);
    setConfirmClearFailed(false);
    setReopenError('');
    try {
      for (const item of retryable) {
        await apiJson(`/api/jobs/${encodeURIComponent(item.job_id)}`, { method: 'DELETE' });
        setRetryable((prev) => prev.filter((r) => r.job_id !== item.job_id));
        onJobDeleted?.(item.job_id);
      }
    } catch (e) {
      setReopenError(e?.message || 'Could not delete all failed projects.');
    } finally {
      setClearingFailed(false);
    }
  };

  if (videos === null && !error) {
    return <div className="flex justify-center py-20"><Loader2 className="animate-spin text-brass" /></div>;
  }

  return (
    <div className="h-full overflow-y-auto p-8 max-w-5xl mx-auto animate-fade">
      <p className="eyebrow mb-1.5">07 · HISTORY</p>
      <h1 className="font-display lowercase text-2xl text-ink mb-2">Your library</h1>
      <p className="text-muted text-sm mb-8 lowercase">
        {billingEnabled
          ? "All the shorts you've generated, saved while your plan is active. Kept for 7 days after your plan ends. Reopen a project to keep editing its clips."
          : "All the shorts you've generated locally on disk. Reopen a project to keep editing, downloading, or publishing its clips."}
      </p>

      {error && <p className="text-danger text-sm">{error}</p>}
      {reopenError && <p className="text-danger text-sm mb-4">{reopenError}</p>}

      {activeJobs.length > 0 && (
        <div className="mb-8 space-y-2">
          <p className="eyebrow">IN PROGRESS · LIVE CLIP GENERATION ({activeJobs.length})</p>
          <div className="space-y-2">
            {activeJobs.map((item) => {
              const isCurrent = currentJobId === item.job_id;
              return (
                <div key={item.job_id} className="card px-4 py-3 border-brass/40 flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <Loader2 size={14} className="animate-spin text-brass shrink-0" />
                      <p className="text-sm text-ink font-medium truncate" title={item.title}>{item.title}</p>
                      <span className="badge-brass text-[10px] shrink-0">{(item.status || 'processing').toUpperCase()}</span>
                    </div>
                    {item.last_log && (
                      <p className="readout mt-1 truncate" title={item.last_log}>{item.last_log}</p>
                    )}
                  </div>
                  {onOpenActiveJob && (
                    <button
                      type="button"
                      onClick={() => onOpenActiveJob(item.job_id)}
                      className="btn-primary px-3 py-2 text-xs shrink-0"
                    >
                      <Activity size={14} /> {isCurrent ? 'open live view' : 'back to generation'}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {retryable.length > 0 && (
        <div className="mb-8 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="eyebrow">INTERRUPTED / FAILED · TRANSCRIPT RETAINED ({retryable.length})</p>
            {!billingEnabled && (
              confirmClearFailed ? (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={clearingFailed}
                    onClick={handleClearAllFailed}
                    className="btn-ghost px-2.5 py-1 text-xs text-danger border-danger/40"
                  >
                    {clearingFailed ? 'deleting…' : `confirm delete all (${retryable.length})`}
                  </button>
                  <button
                    type="button"
                    disabled={clearingFailed}
                    onClick={() => setConfirmClearFailed(false)}
                    className="btn-ghost px-2.5 py-1 text-xs"
                  >
                    cancel
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={clearingFailed || !!deletingId}
                  onClick={() => setConfirmClearFailed(true)}
                  className="btn-ghost px-2.5 py-1 text-xs text-muted hover:text-danger"
                >
                  <Trash2 size={12} /> delete all failed
                </button>
              )
            )}
          </div>
          <div className="space-y-2">
            {retryable.map((item) => {
              const busy = retryingId === item.job_id || deletingId === item.job_id || clearingFailed;
              return (
                <div key={item.job_id} className="card px-4 py-3 flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-ink font-medium truncate" title={item.title}>{item.title}</p>
                    <p className="readout mt-0.5">
                      {fmtDate(item.created_at)}
                      {item.size_bytes ? ` · ${fmtSize(item.size_bytes)}` : ''}
                      {' · transcript saved (skips download & whisper)'}
                    </p>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    {onRetryJob && (
                      <button
                        type="button"
                        disabled={!!retryingId || busy}
                        onClick={async () => {
                          setRetryingId(item.job_id);
                          try { await onRetryJob(item.job_id); } finally { setRetryingId(null); }
                        }}
                        className="btn-primary px-3 py-2 text-xs"
                      >
                        {retryingId === item.job_id
                          ? <><Loader2 size={14} className="animate-spin" /> retrying…</>
                          : <><RotateCcw size={14} /> retry clip detection</>}
                      </button>
                    )}
                    {!billingEnabled && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDeleteJob(item.job_id)}
                        className="btn-ghost px-3 py-2 text-xs text-muted hover:text-danger"
                        title="Delete failed project and free disk space"
                      >
                        {deletingId === item.job_id
                          ? <><Loader2 size={14} className="animate-spin" /> deleting…</>
                          : <><Trash2 size={14} /> delete</>}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {videos && videos.length === 0 && retryable.length === 0 && activeJobs.length === 0 && (
        <div className="text-center py-20 text-muted">
          <Film size={40} className="mx-auto mb-4 text-muted" />
          <p className="lowercase">No videos yet. Generate your first short from the Clip Generator.</p>
        </div>
      )}

      <div className="space-y-10">
        {groups.map(([jobId, vids]) => {
          const project = projects[jobId];
          return (
            <section key={jobId}>
              <div className="flex flex-wrap items-center justify-between gap-3 mb-4 pb-2 border-b border-rule">
                <div className="min-w-0">
                  <p className="text-sm text-ink font-medium truncate" title={project?.title || vids[0]?.title}>
                    {project?.title || vids[0]?.title || 'Project'}
                  </p>
                  <p className="readout mt-0.5">
                    {fmtDate(vids[0]?.created_at)} · {vids.length} clip{vids.length === 1 ? '' : 's'}
                  </p>
                </div>
                {project && onReopenProject && (
                  <button
                    onClick={() => handleReopen(jobId)}
                    disabled={!!reopening}
                    className="btn-ghost px-3 py-2 text-xs shrink-0"
                    title="Restore this project in the Clip Generator to keep editing subtitles, hooks, effects and dubbing"
                  >
                    {reopening === jobId
                      ? <><Loader2 size={14} className="animate-spin" /> reopening…</>
                      : <><FolderOpen size={14} /> reopen project</>}
                  </button>
                )}
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-5">
                {vids.map((v) => (
                  <div key={v.id} className="card card-hover overflow-hidden group">
                    <div className="aspect-[9/16] bg-black">
                      <video src={v.view_url} controls preload="metadata" className="w-full h-full object-contain" />
                    </div>
                    <div className="p-3">
                      <p className="text-sm text-ink font-medium line-clamp-2 mb-1" title={v.title}>{v.title || 'Short'}</p>
                      <div className="flex items-center justify-between">
                        <span className="readout">{fmtDate(v.created_at)}</span>
                        <a href={v.download_url} download={v.filename || 'clip.mp4'} className="text-micro font-mono uppercase text-brass hover:text-ink flex items-center gap-1 transition-colors" title="Download">
                          <Download size={14} /> Download
                        </a>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
