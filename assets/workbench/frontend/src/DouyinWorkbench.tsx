import { useEffect, useState, type FormEvent } from 'react';
import { BarChart3, Bot, ExternalLink, MessageSquareText, Search, Send, Star } from 'lucide-react';
import { api, fmtFullDate, fmtNumber } from './api';
import DouyinProject, { type ProjectOption } from './DouyinProject';
import { ActionPreview, DouyinAvatar, requestPreview, type Preview } from './DouyinActions';
import { QuestionLibrary, TikHubCommentsOption } from './CreatorInsights';
import { useRecording } from './RecordingMode';
import CreatorPublish from './CreatorPublish';
import './douyin.css';

const tabs = [
  { id: 'topics', label: '评论选题', icon: MessageSquareText },
  { id: 'review', label: '作品复盘', icon: BarChart3 },
  { id: 'search', label: '抖音搜索', icon: Search },
  { id: 'publish', label: '成片投稿', icon: Send },
  { id: 'avatar', label: 'AI 分身', icon: Bot },
] as const;
export type DouyinView = typeof tabs[number]['id'];

type Metrics = { likes?: number | null; comments?: number | null; shares?: number | null; favorites?: number | null };
type Work = Metrics & {
  id: string; title: string; url: string; published_at?: string; sampled_at?: string;
  category?: string; project_id?: string; project_title?: string;
};
type Account = { name: string; followers?: number | null };
type WorkList = { account: Account; items: Work[]; categories: string[] };
type Comment = { id: string; text: string; nickname?: string; likes?: number };
type CommentBatch = { batch_id: string; items: Comment[]; work: Work; has_more: boolean; source?: string };
type Evidence = { id: string; question: string; work_title: string; work_url: string };
type Topic = { id: string; title: string; category: string; count: number; hook: string; evidence: Evidence[] };
type TopicBatch = {
  batch_id: string; items: Topic[]; scanned: number; work_count: number; source?: string;
  failed: { id: string; title: string; message: string }[];
};
type SearchHit = Work & { author: string; cover?: string; reference_text?: string };
type SearchBatch = {
  batch_id: string; items: SearchHit[]; has_more: boolean;
  comparison: { local_count: number; overlap_count: number; last_observed_at?: string };
};
type Notice = (text: string, isError?: boolean) => void;
const metrics = [
  ['likes', '点赞'], ['comments', '评论'], ['shares', '分享'], ['favorites', '收藏'],
] as const;

function median(values: Array<number | null | undefined>) {
  const measured = values.filter((value): value is number => value != null).sort((a, b) => a - b);
  if (!measured.length) return null;
  const middle = Math.floor(measured.length / 2);
  return measured.length % 2 ? measured[middle] : (measured[middle - 1] + measured[middle]) / 2;
}

function MetricsLine({ work }: { work: Metrics }) {
  return <dl className="dy-metrics">{metrics.map(([key, label]) =>
    <div key={key}><dt>{label}</dt><dd>{fmtNumber(work[key])}</dd></div>
  )}</dl>;
}

function Link({ url, label = '去抖音看' }: { url: string; label?: string }) {
  return <a href={url} target="_blank" rel="noreferrer">{label} <ExternalLink size={13}/></a>;
}

function ErrorText({ value }: { value: string }) {
  return value ? <p className="dy-error" role="alert">{value}</p> : null;
}

function Comments({ batch, onClose, notify }: { batch: CommentBatch; onClose: () => void; notify: Notice }) {
  const recording = useRecording();
  const [selection, setSelection] = useState<Comment>();
  const [text, setText] = useState('');
  const [preview, setPreview] = useState<Preview>();
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!selection || working) return;
    setWorking(true);
    setError('');
    try {
      setPreview(await requestPreview('reply', { text, batch_id: batch.batch_id, comment_id: selection.id }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setWorking(false);
    }
  }
  return <section className="dy-panel">
    <div className="dy-bar"><h3>作品评论</h3>
      <button type="button" className="button" disabled={Boolean(preview) && !recording.active} onClick={onClose}>收起</button>
    </div>
    <p><Link url={batch.work.url} label={batch.work.title}/></p>
    <p className="muted">{batch.source && batch.source + ' · '}已读取 {batch.items.length} 条评论{batch.has_more ? '，当前显示第一页' : ''}</p>
    <ul className="dy-list">{batch.items.map(row => <li key={row.id}><div>
      {row.nickname && <span className="ci-comment-name"><span className="ci-avatar-placeholder" aria-hidden="true">
        {recording.active ? '·' : Array.from(row.nickname)[0]}</span>{recording.name(row.nickname)}</span>}
      <p>{recording.text(row.text)}</p><small className="muted">点赞 {fmtNumber(row.likes)}</small></div>
      {!recording.active && <button type="button" className="button" disabled={working || Boolean(preview)}
        onClick={() => { setSelection(row); setText(''); setError(''); }}>拟回复</button>}
    </li>)}</ul>
    {selection && !preview && !recording.active && <form className="dy-form" onSubmit={prepare}>
      <label className="field">回复「{selection.text}」<textarea required maxLength={500} rows={3}
        value={text} onChange={e => setText(e.target.value)}/></label>
      <div className="dy-actions"><button type="submit" className="button primary" disabled={working || !text.trim()}>预览回复</button>
        <button type="button" className="button" disabled={working} onClick={() => setSelection(undefined)}>取消</button></div>
    </form>}
    <ErrorText value={error}/>
    {preview && !recording.active && <ActionPreview key={preview.id} preview={preview} onCancel={() => setPreview(undefined)} onFinish={receipt => {
      notify(receipt.message || '已记录本次操作。', receipt.state !== 'submitted');
      setPreview(undefined);
      setSelection(undefined);
    }}/>}
  </section>;
}

function WorkMapping({ work, categories, projects, onSave }: {
  work: Work; categories: string[]; projects: ProjectOption[];
  onSave: (workId: string, category: string, project: string) => Promise<void>;
}) {
  const [category, setCategory] = useState(work.category || '');
  const [project, setProject] = useState(work.project_id || '');
  const [saving, setSaving] = useState(false);
  const changed = category !== (work.category || '') || project !== (work.project_id || '');
  async function save() {
    setSaving(true);
    try { await onSave(work.id, category, project); }
    finally { setSaving(false); }
  }
  return <div className="dy-actions dy-mapping">
    <select aria-label={'作品分类 · ' + work.title} value={category} onChange={e => setCategory(e.target.value)}>
      <option value="">未分类</option>{categories.map(label => <option key={label}>{label}</option>)}
    </select>
    <select aria-label={'关联项目 · ' + work.title} value={project} onChange={e => setProject(e.target.value)}>
      <option value="">关联创作项目</option>{projects.map(row => <option value={row.id} key={row.id}>{row.title}</option>)}
    </select>
    <button type="button" className="button" disabled={saving || !changed} onClick={() => void save()}>
      {saving ? '保存中…' : '保存'}</button>
  </div>;
}

export default function DouyinWorkbench({ view, setView, notify, onSaved, openMaterial, initialProject = '', commentPrice }: {
  initialProject?: string; commentPrice?: number; view: DouyinView; setView: (value: DouyinView) => void; notify: Notice;
  onSaved: () => void; openMaterial: (id: string) => void;
}) {
  const recording = useRecording();
  const recordingText = recording.text;
  const [status, setStatus] = useState<{ installed: boolean; logged_in: boolean; reauthorization_required?: boolean }>();
  const [projects, setProjects] = useState<ProjectOption[]>([]);
  const [projectId, setProjectId] = useState(initialProject);
  const [works, setWorks] = useState<WorkList>();
  const [selection, setSelection] = useState<string[]>([]);
  const [useTikHub, setUseTikHub] = useState(false);
  const [pasteWork, setPasteWork] = useState('');
  const [pasted, setPasted] = useState('');
  const [topics, setTopics] = useState<TopicBatch>();
  const [commentBatch, setComments] = useState<CommentBatch>();
  const [category, setCategory] = useState('');
  const [sortWork, setSortWork] = useState<'published_at' | typeof metrics[number][0]>('published_at');
  const [savingItem, setSavingItem] = useState('');
  const [saved, setSaved] = useState(new Set<string>());
  const [keyword, setKeyword] = useState('');
  const [days, setDays] = useState(7);
  const [sort, setSort] = useState(1);
  const [search, setSearch] = useState<SearchBatch>();
  const [loading, setLoading] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    api<typeof status>('/douyin/status').then(result => { if (live) setStatus(result); })
      .catch((e: Error) => { if (live) setError(e.message); });
    api<ProjectOption[]>('/projects').then(result => { if (live) setProjects(result); })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, []);

  function selectTab(value: DouyinView) {
    setProjectId('');
    setError('');
    setView(value);
  }

  async function loadWorks(sync = true) {
    setError('');
    setLoading('works');
    try {
      const value = await api<WorkList>(sync ? '/douyin/works/sync' : '/douyin/works', sync ? 'POST' : 'GET', sync ? {} : undefined);
      setWorks(value);
      setSelection(value.items.slice(0, 3).map(row => row.id));
      setPasteWork(id => id && value.items.some(row => row.id === id) ? id : value.items[0]?.id || '');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading('');
    }
  }

  async function findTopics() {
    setLoading('topics');
    setError('');
    try {
      setTopics(await api<TopicBatch>('/douyin/topics', 'POST', { ids: selection, use_tikhub: useTikHub }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading('');
    }
  }

  async function submitPasted(event: FormEvent) {
    event.preventDefault();
    if (!pasteWork || !pasted.trim() || loading) return;
    setLoading('pasted');
    setError('');
    try {
      setTopics(await api<TopicBatch>('/douyin/pasted-comments', 'POST', {work_id: pasteWork, text: pasted}));
      setPasted('');
      notify('评论已录入观众问题库。');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading('');
    }
  }

  async function saveTopic(idea: Topic, createProject: boolean) {
    if (!topics || savingItem) return;
    setSavingItem(idea.id);
    setError('');
    try {
      const result = await api<{ id: string; project_id?: string }>('/douyin/topics/' + topics.batch_id + '/' + idea.id,
        'POST', { create_project: createProject });
      setSaved(old => new Set([...old, idea.id]));
      onSaved();
      if (result.project_id) {
        setProjectId(result.project_id);
        setProjects(rows => rows.some(row => row.id === result.project_id) ? rows : [{ id: result.project_id!, title: idea.title }, ...rows]);
      } else {
        notify('评论选题已加入备选。');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSavingItem('');
    }
  }

  async function viewComments(identity: string) {
    setLoading(identity);
    setError('');
    try {
      setComments(await api<CommentBatch>('/douyin/works/' + identity + '/comments', useTikHub ? 'POST' : 'GET'));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading('');
    }
  }

  async function saveMapping(id: string, group: string, project: string) {
    try {
      await api('/douyin/works/' + id, 'PATCH', { category: group, project_id: project || null });
      setWorks(state => state ? { ...state, items: state.items.map(row => row.id === id ? {
        ...row, category: group, project_id: project, project_title: projects.find(p => p.id === project)?.title,
      } : row) } : state);
      notify('作品分类和项目关联已保存。');
    } catch (e) {
      notify((e as Error).message, true);
    }
  }

  async function findVideos(event: FormEvent) {
    event.preventDefault();
    if (!keyword.trim() || loading) return;
    setLoading('search');
    setSearch(undefined);
    setError('');
    try {
      setSearch(await api<SearchBatch>('/douyin/search', 'POST', { keyword: keyword.trim(), days, sort }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading('');
    }
  }

  async function saveVideo(id: string) {
    if (!search || savingItem) return;
    setSavingItem(id);
    setError('');
    try {
      await api('/douyin/search/' + search.batch_id + '/' + id, 'POST', {});
      setSaved(old => new Set([...old, id]));
      onSaved();
      notify('已保存到工作台。');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSavingItem('');
    }
  }

  const visibleWorks = (works?.items || []).filter(row => !category || row.category === category)
    .slice().sort((a, b) => sortWork === 'published_at'
      ? (b.published_at || '').localeCompare(a.published_at || '')
      : (b[sortWork] ?? -1) - (a[sortWork] ?? -1));

  return <div className="dy-stack douyin-workbench">
    <section className="page-heading dy-heading"><div><h1>抖音工作台<span className="heading-dot"/></h1>
      {works?.account && <p>{works.account.name}{works.account.followers != null && ' · ' + fmtNumber(works.account.followers) + ' 粉丝'}</p>}
    </div></section>
    {status && (!status.installed || !status.logged_in) && <p className="dy-error" role="status">
      {status.installed ? '请先在本机通过抖音 CLI 扫码登录，再刷新工作台。' : '请先在本机安装抖音开放 CLI。'}
    </p>}
    <nav className="dy-tabs" aria-label="抖音功能">
      {tabs.map(item => <button type="button" className={'button' + (item.id === view ? ' primary' : '')}
        key={item.id} aria-current={item.id === view ? 'page' : undefined}
        onClick={() => selectTab(item.id)}><item.icon size={16}/>{item.label}</button>)}
    </nav>
    <ErrorText value={error}/>
    {projectId ? <DouyinProject key={projectId} id={projectId} onBack={() => setProjectId('')}/> : <>
      {(view === 'topics' || view === 'review') && <div className="dy-stack">
        {view === 'topics' && <QuestionLibrary revision={topics?.batch_id || ''} notify={notify}
          onSave={onSaved} onProject={(id, title) => {
            setProjectId(id);
            setProjects(rows => rows.some(row => row.id === id) ? rows : [{id, title}, ...rows]);
          }}/>}
        <section className="dy-panel">
          <div className="dy-bar">
            <h2>{view === 'topics' ? '从评论找选题' : '我的作品'}</h2>
            <div className="dy-actions">
              <button type="button" className="button" disabled={Boolean(loading)} onClick={() => void loadWorks(false)}>查看已同步作品</button>
              <button type="button" className="button primary" disabled={Boolean(loading) || status?.logged_in === false}
                onClick={() => void loadWorks()}>{loading === 'works' ? '读取中…' : '同步最近 10 条作品'}</button>
            </div>
          </div>
          <div className="ci-options">
            <TikHubCommentsOption active={useTikHub} onChange={setUseTikHub} price={commentPrice}
              max={view === 'topics' ? selection.length : 1} disabled={Boolean(loading)}/>
          </div>
          {view === 'topics' ? <>
            {projects.length > 0 && <details className="dy-evidence"><summary>打开已有创作项目</summary>
              <ul className="dy-list">{projects.map(project => <li key={project.id}>
                <button type="button" className="button dy-hook" onClick={() => setProjectId(project.id)}>{recordingText(project.title)}</button>
              </li>)}</ul>
            </details>}
            <p className="muted">选最多 3 条作品，每条读取一页评论。工作台按问题和工具整理最多 3 个选题。</p>
            {works && !works.items.length && <p>当前还没有已同步的作品。</p>}
            <ul className="dy-list">{works?.items.slice(0, 10).map(work => <li key={work.id}>
              <label className="check-line dy-check">
                <input type="checkbox" checked={selection.includes(work.id)}
                  disabled={Boolean(loading) || !selection.includes(work.id) && selection.length >= 3}
                  onChange={e => {
                    setSelection(old => e.target.checked ? [...old, work.id] : old.filter(id => id !== work.id));
                    setTopics(undefined);
                  }}/>
                <span>{work.title}</span>
              </label>
              <span className="muted">{fmtNumber(work.comments)} 条评论</span>
            </li>)}</ul>
            {Boolean(works?.items.length) && <button type="button" className="button primary"
              disabled={Boolean(loading) || selection.length === 0} onClick={() => void findTopics()}>
              {loading === 'topics' ? '正在读取评论…' : '从所选作品找选题'}
            </button>}
            {Boolean(works?.items.length) && <details className="dy-evidence">
              <summary>粘贴评论整理选题</summary>
              {!recording.active ? <form className="dy-form" onSubmit={submitPasted}>
                <label className="field">评论所属作品<select value={pasteWork} onChange={e => setPasteWork(e.target.value)} required>
                  {works?.items.map(work => <option key={work.id} value={work.id}>{work.title}</option>)}
                </select></label>
                <label className="field">评论原话<textarea value={pasted} onChange={e => setPasted(e.target.value)}
                  rows={4} maxLength={30060} placeholder="每行一条，最多 60 条" required/></label>
                <p className="muted">同一作品相同文字按一条计。粘贴后直接在本机整理。</p>
                <button type="submit" className="button" disabled={Boolean(loading) || !pasted.trim()}>录入并整理</button>
              </form> : <p className="muted">退出录屏模式后可粘贴评论。</p>}
            </details>}
          </> : <>
            <p className="muted">按已同步的互动数据整理作品。播放、完播和涨粉请在创作者后台核对。</p>
            {works && <div className="dy-actions dy-filters">
              <label>分类 <select value={category} onChange={e => setCategory(e.target.value)}>
                <option value="">所有分类</option>{works.categories.map(label => <option key={label}>{label}</option>)}
              </select></label>
              <label>排序 <select value={sortWork} onChange={e => setSortWork(e.target.value as typeof sortWork)}>
                <option value="published_at">最近发布</option>{metrics.map(([key, label]) => <option value={key} key={key}>{label}最多</option>)}
              </select></label>
              <span className="muted">{visibleWorks.length} 条作品</span>
            </div>}
            {works && !category && works.categories.some(label => visibleWorks.some(work => work.category === label)) &&
              <div className="dy-summary-grid" aria-label="按内容分类比较互动中位数">{works.categories.map(label => {
                const group = visibleWorks.filter(work => work.category === label);
                return group.length > 0 && <div className="dy-result" key={label}>
                  <strong>{label}</strong><p className="muted">{group.length} 条 · 互动中位数</p>
                  <MetricsLine work={{ likes: median(group.map(row => row.likes)), comments: median(group.map(row => row.comments)),
                    shares: median(group.map(row => row.shares)), favorites: median(group.map(row => row.favorites)) }}/>
                </div>;
              })}</div>}
            {works && !visibleWorks.length && <p>当前分类还没有已同步的作品。</p>}
            <ul className="dy-list dy-works">{visibleWorks.map(work => <li key={work.id}>
              <div className="dy-work-main">
                <h3>{work.title}</h3>
                <p className="muted">发布于 {fmtFullDate(work.published_at)} · 数据采集于 {fmtFullDate(work.sampled_at)}</p>
                <MetricsLine work={work}/>
                <WorkMapping key={work.id + (work.category || '') + (work.project_id || '')}
                  work={work} categories={works!.categories} projects={projects} onSave={saveMapping}/>
                <div className="dy-actions">
                  <Link url={work.url}/>
                  <button type="button" className="button" disabled={Boolean(loading)}
                    onClick={() => void viewComments(work.id)}>{loading === work.id ? '读取中…' : '读评论 / 拟回复'}</button>
                  {work.project_id && <button type="button" className="button" onClick={() => setProjectId(work.project_id || '')}>打开关联项目</button>}
                </div>
              </div>
            </li>)}</ul>
          </>}
        </section>
        {view === 'review' && commentBatch && <Comments key={commentBatch.batch_id} batch={commentBatch}
          onClose={() => setComments(undefined)} notify={notify}/>}
        {view === 'topics' && topics && <section className="dy-panel">
          <h2>评论选题结果</h2>
          <p className="muted">{topics.source ? topics.source + ' · ' : ''}本次从 {topics.work_count} 条作品整理 {topics.scanned} 条评论，出现次数以本次样本为准。</p>
          {topics.failed.map(row => <p className="dy-error" key={row.id}>{row.title} · {row.message}</p>)}
          {!topics.items.length && <p>{topics.work_count ? '本次样本中没有整理出明确的观众问题。' : '本次未能读取评论。也可以在上方粘贴评论继续。'}</p>}
          <div className="dy-stack">{topics.items.map(idea => <article className="dy-result" key={idea.id}>
            <h3>{recordingText(idea.title)}</h3><p className="muted">{idea.category} · 样本内出现 {idea.count} 次</p>
            <p><strong>建议开头</strong>　{recordingText(idea.hook)}</p>
            <details className="dy-evidence" open><summary>观众原问题和来源</summary>
              <ul>{idea.evidence.map(row => <li key={row.id}><q>{recordingText(row.question)}</q>{' '}<Link url={row.work_url} label={row.work_title}/></li>)}</ul>
            </details>
            <div className="dy-actions">
              <button type="button" className="button" disabled={Boolean(savingItem) || saved.has(idea.id)}
                onClick={() => void saveTopic(idea, false)}><Star size={15}/>{saved.has(idea.id) ? '已入备选' : '加入备选'}</button>
              <button type="button" className="button primary" disabled={Boolean(savingItem)}
                onClick={() => void saveTopic(idea, true)}>用这个选题写稿</button>
            </div>
          </article>)}</div>
        </section>}
      </div>}
      {view === 'search' && <div className="dy-stack"><section className="dy-panel">
        <h2>按关键词找抖音素材</h2>
        <form className="dy-form" onSubmit={findVideos}>
          <label className="field">关键词<input required maxLength={100} value={keyword}
            placeholder="例如 Claude Code 剪辑" onChange={e => setKeyword(e.target.value)}/></label>
          <div className="dy-form-grid">
            <label className="field">发布时间<select value={days} onChange={e => setDays(Number(e.target.value))}>
              <option value={7}>近 7 天</option><option value={1}>近 1 天</option><option value={180}>近半年</option><option value={0}>不限</option>
            </select></label>
            <label className="field">排序<select value={sort} onChange={e => setSort(Number(e.target.value))}>
              <option value={1}>点赞最多</option><option value={2}>最新发布</option><option value={0}>综合</option>
            </select></label>
          </div>
          <div className="dy-actions"><button type="submit" className="button primary"
            disabled={Boolean(loading) || status?.logged_in === false}><Search size={16}/>{loading === 'search' ? '正在找素材…' : '用抖音官方搜索'}</button></div>
        </form>
      </section>
        {search && <section className="dy-panel">
          <h2>搜索样本</h2><p className="muted">{search.items.length} 条结果{search.has_more ? ' · 当前显示第一页' : ''}</p>
          <p className="muted">{search.comparison.local_count > 0
            ? '同词 TikHub 本机样本 ' + search.comparison.local_count + ' 条 · 与本页重合 ' + search.comparison.overlap_count + ' 条 · 上次记录 ' + fmtFullDate(search.comparison.last_observed_at)
            : '本机暂无同关键词和时间范围的 TikHub 样本。'}</p>
          <div className="dy-stack">{search.items.map(work => <article key={work.id} className="dy-result dy-search-result">
            {work.cover && <img src={work.cover} alt="" loading="lazy"/>}
            <div><h3><Link url={work.url} label={work.title}/></h3>
              <p className="muted">{work.author} · {fmtFullDate(work.published_at)}</p>
              <MetricsLine work={work}/>
              {work.reference_text && <details className="dy-evidence"><summary>平台返回的作品文本</summary><p>{work.reference_text}</p></details>}
              <div className="dy-actions">
                <button type="button" className="button" disabled={Boolean(savingItem) || saved.has(work.id)}
                  onClick={() => void saveVideo(work.id)}><Star size={15}/>{saved.has(work.id) ? '已保存' : '加入备选'}</button>
                {saved.has(work.id) && <button type="button" className="button" onClick={() => openMaterial(work.id)}>打开素材</button>}
              </div>
            </div>
          </article>)}</div>
        </section>}
      </div>}
      {view === 'publish' && <CreatorPublish/>}
      {view === 'avatar' && <DouyinAvatar/>}
    </>}
  </div>;
}

