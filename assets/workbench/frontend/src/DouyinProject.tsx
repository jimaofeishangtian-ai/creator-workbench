import { useEffect, useState } from 'react';
import { Download, FilePenLine, Sparkles } from 'lucide-react';
import { api } from './api';
import { useRecording } from './RecordingMode';

export type ProjectOption = { id: string; title: string };
type Hook = { text: string; visual?: string; audio?: string } | string;
type Project = ProjectOption & {
  revision: number;
  duration: number;
  stage: string;
  hooks: Hook[];
  selected_hook: string;
  content: string;
  script_kind: string;
  shooting_plan: Array<string | { item?: string; description?: string }>;
  video?: { url: string; transcript?: { text: string } };
};

function hookText(hook: Hook) {
  return typeof hook === 'string' ? hook : hook.text;
}

export default function DouyinProject({ id, onBack, openingSeconds = 5, manual = false }: {
  id: string; onBack: () => void; openingSeconds?: number; manual?: boolean;
}) {
  const recording = useRecording();
  const [project, setProject] = useState<Project>();
  const [form, setForm] = useState({ title: '', selected_hook: '', content: '' });
  const [working, setWorking] = useState('');
  const [jobId, setJobId] = useState('');
  const [error, setError] = useState('');
  const [jobMessage, setJobMessage] = useState('');

  function fill(value: Project) {
    setProject(value);
    setForm({ title: value.title, selected_hook: value.selected_hook, content: value.content });
  }

  useEffect(() => {
    let live = true;
    api<Project>('/projects/' + id).then(value => { if (live) fill(value); })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [id]);

  useEffect(() => {
    if (!jobId) return;
    let live = true;
    let timer: number | undefined;
    async function poll() {
      try {
        const job = await api<{ status: string; message: string }>('/jobs/' + jobId);
        if (!live) return;
        timer = undefined;
        setJobMessage(job.message);
        if (['queued', 'running'].includes(job.status)) {
          timer = window.setTimeout(poll, 1500);
          return;
        }
        if (job.status === 'succeeded') {
          const value = await api<Project>('/projects/' + id);
          if (live) fill(value);
        } else {
          setError(job.message || '任务未完成，请查看任务中心。');
        }
      } catch (e) {
        if (live) setError((e as Error).message);
      } finally {
        if (live && timer === undefined) setJobId('');
      }
    }
    void poll();
    return () => { live = false; if (timer !== undefined) window.clearTimeout(timer); };
  }, [id, jobId]);

  async function save(action: 'save' | 'hooks' | 'script' | 'final') {
    if (!project || working || jobId) return;
    setWorking(action);
    setError('');
    setJobMessage('');
    try {
      const changed = form.title !== project.title || form.selected_hook !== project.selected_hook || form.content !== project.content;
      const latest = changed || action === 'final'
        ? await api<Project>('/projects/' + id, 'PATCH', {
            revision: project.revision,
            changes: { ...form, ...(action === 'final' ? { stage: '已定稿' } : {}) },
          })
        : project;
      fill(latest);
      if (action === 'hooks' || action === 'script') {
        const job = await api<{ job_id: string }>('/jobs', 'POST', { kind: action, payload: { project_id: id, revision: latest.revision } });
        setJobId(job.job_id);
        setJobMessage('任务已提交');
      } else {
        setJobMessage(action === 'final' ? '已定稿' : '已保存');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setWorking('');
    }
  }

  const busy = Boolean(working || jobId);
  return <section className="dy-panel">
    <div className="dy-bar">
      <h2><FilePenLine size={20}/> 创作项目</h2>
      <button type="button" className="button" onClick={onBack}>返回选题</button>
    </div>
    {error && <p className="dy-error" role="alert">{error}</p>}
    {!project && !error && <p role="status">正在读取创作项目…</p>}
    {project && <>
      <p className="muted">{project.stage} · 第 {project.revision} 版</p>
      {project.video?.transcript?.text && <details className="dy-evidence">
        <summary>查看创作依据</summary>
        <p className="dy-multiline">{recording.text(project.video.transcript.text)}</p>
        <a href={project.video.url} target="_blank" rel="noreferrer">查看来源作品</a>
      </details>}
      <label className="field">选题名称<input readOnly={recording.active} value={recording.text(form.title)} maxLength={2000} disabled={busy}
        onChange={e => setForm({ ...form, title: e.target.value })}/></label>
      <div className="dy-bar">
        <h3>前 {openingSeconds} 秒</h3>
        {!manual && <button type="button" className="button" disabled={busy} onClick={() => void save('hooks')}><Sparkles size={15}/>生成 3 个开头</button>}
      </div>
      {project.hooks.length > 0 && <div className="dy-stack">{project.hooks.map((hook, i) =>
        <button type="button" className="button dy-hook" key={i} disabled={busy || !hookText(hook)}
          onClick={() => setForm({ ...form, selected_hook: hookText(hook) })}>
          <span>{recording.text(hookText(hook))}{typeof hook !== 'string' && (hook.visual || hook.audio) && <small className="muted" style={{ display: 'block' }}>{recording.text(hook.visual || hook.audio || '')}</small>}</span>
        </button>)}</div>}
      <label className="field">选定的开头<textarea rows={3} readOnly={recording.active} value={recording.text(form.selected_hook)} disabled={busy}
        onChange={e => setForm({ ...form, selected_hook: e.target.value })}/></label>
      <div className="dy-bar">
        <h3>口播稿</h3>
        {!manual && <button type="button" className="button" disabled={busy || !form.selected_hook.trim()} onClick={() => void save('script')}>
          <Sparkles size={15}/>生成口播稿
        </button>}
      </div>
      <label className="field">正文<textarea rows={10} readOnly={recording.active} value={recording.text(form.content)} disabled={busy}
        onChange={e => setForm({ ...form, content: e.target.value })}/></label>
      <div className="dy-actions">
        <button type="button" className="button primary" disabled={busy} onClick={() => void save('save')}>保存</button>
        <button type="button" className="button" disabled={busy || !form.content.trim() || !form.selected_hook.trim()}
          onClick={() => void save('final')}>确认定稿</button>
        {!recording.active && <a className="button" href={'/api/projects/' + id + '/export?format=markdown'}><Download size={15}/>导出 Markdown</a>}
      </div>
      {jobMessage && <p className="muted" role="status">{jobMessage}</p>}
    </>}
  </section>;
}

