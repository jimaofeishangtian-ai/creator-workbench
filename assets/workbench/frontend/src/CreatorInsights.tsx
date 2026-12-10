import { useEffect, useState } from 'react';
import { Bookmark, ExternalLink, FileDown } from 'lucide-react';
import { api, fmtFullDate, fmtNumber } from './api';
import { useRecording } from './RecordingMode';
import './creatorInsights.css';

type Notice = (message: string, error?: boolean, action?: 'jobs') => void;
export type Selection = { id: string; title: string };
type Evidence = { id: string; question: string; work_url: string; work_title: string; likes?: number; replied?: boolean; source?: string };
type Idea = {
  id: string; title: string; hook: string; count: number; source?: string;
  evidence: Evidence[]; replied_count?: number;
  works?: { id: string; title: string; url: string; count: number; replied: number }[];
};
type Sample = {
  id: string; number: number; title: string; url: string; author: string; likes?: number; comments?: number;
  metrics_at?: string; opening: string; text_source: string; comment_count: number;
  comment_refs: string[]; comment_sampled_at?: string; comment_source?: string; issues: string[];
};
type Report = {
  videos: Sample[]; sample_count: number; created_at: string; ideas: Idea[]; evidence: Record<string, Evidence>;
  ai_issue?: string; ai?: { videos: Record<number, {hook: string; structure: string}>;
    shared: {text: string; numbers: number[]}[]; angles: Idea[] };
};
type Job = { id: string; status: string; progress: number; message: string; result?: Report };
type History = Pick<Job, 'id' | 'status'> & {size: number; updated_at: string};
type Library = {items: Idea[]; scanned: number; work_count: number; latest_sampled_at?: string};

function EvidenceList({ rows, replied = false }: { rows: Evidence[]; replied?: boolean }) {
  const { text } = useRecording();
  return <ul className="ci-evidence">{rows.map(row => <li key={row.id}>
    <q>{text(row.question)}</q>
    <small>{row.likes == null ? '' : fmtNumber(row.likes) + ' 赞 · '}
      <a href={row.work_url} target="_blank" rel="noreferrer">{text(row.work_title)}</a>
      {row.source && ' · ' + row.source}
      {replied && !row.source && (row.replied ? ' · 本工作台已提交回复' : ' · 无本工作台回复记录')}
    </small>
  </li>)}</ul>;
}

function IdeaCard({ idea, path, notify, onSave, onProject, library }: {
  idea: Idea; path: string; notify: Notice; onSave: () => void; onProject: (id: string, title: string) => void; library?: boolean;
}) {
  const { text } = useRecording();
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  async function save(create: boolean) {
    setBusy(true);
    try {
      const res = await api<{id: string; project_id?: string}>(path + idea.id, 'POST', {create_project: create});
      setSaved(true);
      onSave();
      if (res.project_id) onProject(res.project_id, idea.title);
      else notify('已加入备选选题。');
    } catch (error) {
      notify((error as Error).message, true);
    } finally {
      setBusy(false);
    }
  }
  return <article className="ci-idea dy-result">
    <h3>{text(idea.title)}</h3>
    <p className="muted">{idea.source && idea.source + ' · '}{idea.count} 条评论
      {Boolean(idea.works?.length) && ' · 涉及 ' + idea.works!.length + ' 条作品'}
      {library && ' · 本工作台已提交回复 ' + (idea.replied_count ?? 0) + ' 条'}</p>
    {!library && <p>{text(idea.hook)}</p>}
    <details className="dy-evidence"><summary>评论原话与出处</summary>
      <EvidenceList rows={idea.evidence} replied={library}/>
      {Boolean(idea.works?.length) && <ul className="ci-work-counts">{idea.works!.map(work => <li key={work.id}>
        <a href={work.url} target="_blank" rel="noreferrer">{text(work.title)}</a> · {work.count} 条
        {library && ' · 已提交回复 ' + work.replied + ' 条'}
      </li>)}</ul>}
    </details>
    <div className="dy-actions">
      <button type="button" className="button" disabled={busy || saved} onClick={() => void save(false)}>
        <Bookmark size={15}/>{saved ? '已加入备选' : '加入备选'}
      </button>
      <button type="button" className="button primary" disabled={busy} onClick={() => void save(true)}>用这个选题写稿</button>
    </div>
  </article>;
}

export function QuestionLibrary({ revision, notify, onSave, onProject }: {
  revision: string; notify: Notice; onSave: () => void; onProject: (id: string, title: string) => void;
}) {
  const [shown, setShown] = useState(false);
  const [library, setLibrary] = useState<Library>();
  const [error, setError] = useState('');
  const [filter, setFilter] = useState(false);
  const [find, setFind] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!shown) return;
    let live = true;
    setError('');
    api<Library>('/douyin/questions')
      .then(value => { if (live) setLibrary(value); })
      .catch((error: Error) => { if (live) { setLibrary(undefined); setError(error.message); } });
    return () => { live = false; };
  }, [shown, revision, attempt]);
  const query = find.trim().toLowerCase();
  const items = library?.items.filter(idea =>
    (!filter || (idea.works?.length ?? 0) > 1) &&
    (!query || idea.title.toLowerCase().includes(query) || idea.evidence.some(row => row.question.toLowerCase().includes(query))),
  ) ?? [];
  return <section className="dy-panel ci-library">
    <div className="dy-bar"><h2>观众问题库</h2><button type="button" className="button" aria-expanded={shown}
      onClick={() => setShown(v => !v)}>{shown ? '收起问题库' : '打开问题库'}</button></div>
    <p className="muted">读取作品评论时自动积累。按作品回查原话和本工作台的回复记录。</p>
    {shown && <>
      {error && <p role="alert" className="dy-error">{error} <button type="button" className="button" onClick={() => setAttempt(v => v+1)}>重试</button></p>}
      {!library && !error && <p role="status">正在读取本机问题库…</p>}
      {library && <>
        <p className="muted">累计样本 {library.scanned} 条评论 · {library.work_count} 条作品
          {library.latest_sampled_at && ' · 最近采集 ' + fmtFullDate(library.latest_sampled_at)}</p>
        <div className="ci-options">
          <input type="search" aria-label="搜索观众问题" placeholder="搜索已有问题" value={find} onChange={e => setFind(e.target.value)}/>
          <label className="check-line"><input type="checkbox" checked={filter} onChange={e => setFilter(e.target.checked)}/>只看跨作品重复</label>
        </div>
        {items.length ? <div className="dy-stack">{items.map(idea => <IdeaCard key={idea.id} idea={idea}
          path="/douyin/questions/" library notify={notify} onSave={onSave} onProject={onProject}/>)}</div>
          : <p>{library.scanned ? '这些样本里没有符合当前筛选的问题。' : '先从下方选作品读取评论。'}</p>}
      </>}
    </>}
  </section>;
}

export function TikHubCommentsOption({ active, onChange, price, max, disabled = false }: {
  active: boolean; onChange: (value: boolean) => void; price?: number; max: number; disabled?: boolean;
}) {
  return <label className="check-line">
    <input type="checkbox" checked={active} disabled={disabled} onChange={e => onChange(e.target.checked)}/>
    用 TikHub 读取公开评论（每条作品最多 1 次{price && max > 0 ? '，本次最多约 ¥' + (price * max).toFixed(3) : '，计入数据预算'}）
  </label>;
}

export function ReferenceComparison({ selected, aiConfigured, commentPrice, notify, onSave, onProject, open }: {
  selected: Selection[]; aiConfigured: boolean; commentPrice?: number; notify: Notice; onSave: () => void;
  onProject: (id: string, title: string) => void; open: (id: string) => void;
}) {
  const [fetchMissing, setFetchMissing] = useState(true);
  const [useAi, setUseAi] = useState(false);
  const [useTikHub, setUseTikHub] = useState(false);
  const [jobId, setJobId] = useState('');
  const [job, setJob] = useState<Job>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [history, setHistory] = useState<History[]>([]);
  const [historyError, setHistoryError] = useState('');
  const { active, text } = useRecording();
  const status = job?.status;
  const pending = Boolean(jobId && jobId !== job?.id) || status === 'queued' || status === 'running';

  useEffect(() => {
    let live = true;
    api<History[]>('/douyin/comparisons').then(value => { if (live) setHistory(value); })
      .catch((err: Error) => { if (live) setHistoryError(err.message); });
    return () => { live = false; };
  }, [status]);
  useEffect(() => {
    if (!jobId) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const next = await api<Job>('/jobs/' + jobId);
        if (!live) return;
        setJob(next);
        setError('');
        if (next.status === 'queued' || next.status === 'running') timer = setTimeout(load, 1500);
      } catch (err) {
        if (live) {
          setError((err as Error).message);
          timer = setTimeout(load, 3000);
        }
      }
    }
    void load();
    return () => { live = false; clearTimeout(timer); };
  }, [jobId]);

  async function start() {
    setBusy(true);
    setError('');
    try {
      const value = await api<{id: string}>('/douyin/comparisons', 'POST', {
        ids: selected.map(row => row.id), fetch_missing: fetchMissing, use_ai: useAi && aiConfigured, use_tikhub: useTikHub,
      });
      if (value.id !== jobId) {
        setJob(undefined);
        setJobId(value.id);
      }
      notify('已提交对照任务，可在任务中心查看。', false, 'jobs');
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const report = job?.status === 'succeeded' ? job.result : undefined;
  function download(value: Report) {
    const lines = ['# 多条视频对照', '', value.videos.length + ' 条选定作品，' + value.sample_count + ' 条评论样本。', ''];
    for (const row of value.videos) {
      lines.push('## ' + row.number + '. ' + text(row.title), row.url,
        '- 本地记录：点赞 ' + fmtNumber(row.likes) + '，评论样本 ' + row.comment_count + ' 条。',
        '- ' + (row.text_source || '文稿未取得') + '：' + text(row.opening));
      const summary = value.ai?.videos[row.number];
      if (summary) lines.push('- AI 归纳：' + text(summary.hook) + ' ' + text(summary.structure));
      for (const ref of row.comment_refs) lines.push('- 评论原话 ' + ref + '：' + text(value.evidence[ref].question));
      lines.push('');
    }
    for (const shared of value.ai?.shared ?? []) lines.push('- AI 归纳（来源 ' + shared.numbers.join('、') + '）：' + text(shared.text));
    for (const idea of [...(value.ai?.angles ?? []), ...value.ideas]) {
      lines.push('', '### ' + text(idea.title), idea.source + '：' + text(idea.hook));
      for (const quote of idea.evidence) lines.push('- ' + text(quote.question) + ' · ' + text(quote.work_title) + ' · ' + quote.work_url);
    }
    const url = URL.createObjectURL(new Blob([lines.join('\n')], {type: 'text/markdown;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = '视频对照-' + value.created_at.slice(0, 10) + '.md';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return <div className="modal-content ci-comparison dy-stack">
    {selected.length ? <ol className="ci-selected">{selected.map(row => <li key={row.id}>{text(row.title)}</li>)}</ol>
      : <p className="muted">从推荐列表勾选 2 至 5 条视频，或打开已有报告。</p>}
    {selected.length >= 2 && <div className="ci-options">
      <label className="check-line"><input type="checkbox" checked={fetchMissing}
        onChange={e => setFetchMissing(e.target.checked)}/>{useTikHub ? '用抖音开放 CLI 补取文稿' : '用抖音开放 CLI 补取文稿和评论'}</label>
      <TikHubCommentsOption active={useTikHub} onChange={setUseTikHub} price={commentPrice} max={selected.length} disabled={busy || pending}/>
      <label className="check-line"><input type="checkbox" checked={useAi} disabled={!aiConfigured}
        onChange={e => setUseAi(e.target.checked)}/>用 DeepSeek 提炼共同角度和选题</label>
      <small className="muted">{useTikHub ? '公开评论每条作品最多读一页，优先复用已有样本。' : fetchMissing ? '每条最多 2 次只读请求、30 条评论，优先复用已有样本。' : '使用已有的本机文稿和评论样本。'}
        {useAi && aiConfigured ? ' 会把节选发给 DeepSeek，模型最多调用 1 次，计入现有预算。' : !aiConfigured ? ' 配置 DeepSeek 后可选用 AI 归纳。' : ''}</small>
      <button type="button" className="button primary" disabled={busy || pending} onClick={() => void start()}>开始对照</button>
    </div>}
    {history.length > 0 && <label className="field">最近的对照报告
      <select value={history.some(row => row.id === jobId) ? jobId : ''} onChange={e => {setJob(undefined); setJobId(e.target.value); setError('');}}>
        <option value="">选择报告</option>{history.map(row => <option key={row.id} value={row.id}>
          {fmtFullDate(row.updated_at)} · {row.size} 条作品{row.status === 'succeeded' ? '' : ' · 处理中'}
        </option>)}
      </select>
    </label>}
    {historyError && <p role="alert" className="dy-error">{historyError}</p>}
    {error && <p role="alert" className="dy-error">{error}</p>}
    {pending && <p role="status">{job?.message || '正在排队…'} {job?.progress || 0}%</p>}
    {job && !pending && !report && <p role="status">{job.message}</p>}
    {report && <>
      <div className="dy-bar"><p className="muted">本次选中 {report.videos.length} 条作品 · {report.sample_count} 条去重评论 · 只反映本次样本</p>
        <button type="button" className="button" onClick={() => download(report)}><FileDown size={16}/>导出 {active ? '打码版' : 'Markdown'}</button></div>
      <div className="ci-samples">{report.videos.map(row => {
        const summary = report.ai?.videos[row.number];
        return <section className="dy-result" key={row.id}>
          <h3>{row.number}. {text(row.title)}</h3>
          <p className="muted">{row.author || '作者未知'} · {fmtNumber(row.likes)} 赞{row.metrics_at && ' · ' + fmtFullDate(row.metrics_at)}</p>
          <p><strong>文稿开头摘录</strong> <small>{row.text_source}</small></p>
          <p>{text(row.opening) || '暂无文稿。可先在素材研读中补充。'}</p>
          {summary && <><p><strong>AI 归纳 · 开头</strong>　{text(summary.hook)}</p>
            <p><strong>AI 归纳 · 结构</strong>　{text(summary.structure)}</p></>}
          <details className="dy-evidence"><summary>评论原话 · 样本 {row.comment_count} 条</summary>
            <p className="muted">{row.comment_sampled_at ? (row.comment_source ? row.comment_source + ' · ' : '') + '采集于 ' + fmtFullDate(row.comment_sampled_at) : '暂无评论样本'}</p>
            <EvidenceList rows={row.comment_refs.map(ref => report.evidence[ref])}/></details>
          {row.issues.map(issue => <p className="dy-error" key={issue}>{issue}</p>)}
          <div className="dy-actions"><button type="button" className="button" onClick={() => open(row.id)}>打开研读</button>
            <a href={row.url} target="_blank" rel="noreferrer">原视频 <ExternalLink size={13}/></a></div>
        </section>;
      })}</div>
      {report.ai_issue && <p className="dy-error">AI 归纳未完成。{report.ai_issue}</p>}
      {Boolean(report.ai?.shared.length) && <section><h3>共同角度 · AI 归纳</h3>
        <ul>{report.ai!.shared.map((row, index) => <li key={index}>{text(row.text)}（作品 {row.numbers.join('、')}）</li>)}</ul></section>}
      <section className="dy-stack"><h3>从评论找拍摄角度</h3>
        {[...(report.ai?.angles ?? []), ...report.ideas].map(idea => <IdeaCard key={jobId + idea.id} idea={idea}
          path={'/douyin/comparisons/' + jobId + '/'} notify={notify} onSave={onSave} onProject={onProject}/>)}
        {!(report.ideas.length || report.ai?.angles.length) && <p className="muted">当前样本还没有足够明确的评论问题。可以先补一批评论。</p>}
      </section>
    </>}
  </div>;
}

