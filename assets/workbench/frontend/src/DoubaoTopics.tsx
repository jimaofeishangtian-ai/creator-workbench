import { useEffect, useState, type FormEvent } from 'react';
import { ArrowLeft, Check, Clipboard, ExternalLink, FilePenLine, Plus, RefreshCw } from 'lucide-react';
import { api, fmtNumber } from './api';
import { CoverDuration, CoverImage, CoverPlayHint } from './CoverImage';
import DouyinProject from './DouyinProject';
import './doubaoTopics.css';

type RankItem = {
  id: string; title: string; url: string; author: string; cover: string | null;
  published_at: string; metrics_at: string; duration: number | null;
  likes: number; comments: number | null; favorites: number | null; shares: number | null;
};
type Job = { id: string; status: string; message: string };
type Ranking = {
  source: 'live' | 'local'; sampled_at: string | null; items: RankItem[];
  pages: number; scanned: number; has_more: boolean; warning: string;
};
type RankState = { ranking: Ranking; latest_job: Job | null; tags: string[]; days: number; max_pages: number; price_per_page: number };
type TopicFields = {
  originality: string; test_result: string; shooting_plan: string; filmed: boolean;
  published_url: string; reported: boolean; minutes: number | null; plays: number | null;
  new_users: number | null; amount: number | null; cost: number | null;
};
type Topic = {
  project_id: string; title: string; video_id: string | null; source_url: string;
  revision: number; reported_at: string | null; updated_at: string; details: TopicFields;
};
type Notice = (message: string, error?: boolean) => void;
type View = 'ranking' | 'topics';

const rankWindows = [
  { days: 1, label: '24 小时' }, { days: 3, label: '3 天' },
  { days: 7, label: '7 天' }, { days: 30, label: '30 天' },
] as const;
type RankDays = (typeof rankWindows)[number]['days'];

const activeJob = (job: Job | null) => job?.status === 'queued' || job?.status === 'running';
const numberText = (value: number) => value.toLocaleString('zh-CN');
function dateText(value: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) : '时间未知';
}

function stage(fields: TopicFields) {
  if (fields.reported) return fields.amount !== null && fields.new_users !== null ? '已结算' : '待结算';
  if (fields.published_url) return '待回填';
  if (fields.filmed) return '待发布';
  return fields.test_result ? '待拍摄' : '待实测';
}

async function copyPlain(text: string, notify: Notice, message: string) {
  try {
    await navigator.clipboard.writeText(text);
    notify(message);
  } catch {
    notify('未能访问剪贴板，可以手动选中页面文字复制。', true);
  }
}

const numericFields = [
  ['minutes', '制作分钟', 1, 1, 100000], ['plays', '播放量', 0, 1, 10 ** 12],
  ['new_users', '有效拉新', 0, 1, 10 ** 9], ['amount', '已结算金额（元）', 0, 0.01, 10 ** 9],
  ['cost', '直接成本（元）', 0, 0.01, 10 ** 9],
] as const;

function TopicEditor({ topic, tags, notify, update, back, openScript }: {
  topic: Topic; tags: string; notify: Notice; update: (topic: Topic) => void; back: () => void; openScript: () => void;
}) {
  const draftKey = `aw-doubao-draft:${topic.project_id}:${topic.revision}`;
  const [fields, setFields] = useState<TopicFields>(() => {
    try {
      const saved = sessionStorage.getItem(draftKey);
      return saved ? { ...topic.details, ...JSON.parse(saved) } : topic.details;
    } catch { return topic.details; }
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const dirty = JSON.stringify(fields) !== JSON.stringify(topic.details);
  const change = <K extends keyof TopicFields>(key: K, value: TopicFields[K]) => setFields(current => ({ ...current, [key]: value }));

  useEffect(() => {
    if (!dirty) return;
    try { sessionStorage.setItem(draftKey, JSON.stringify(fields)); } catch { /* input stays in memory */ }
    function beforeLeave(event: BeforeUnloadEvent) { event.preventDefault(); }
    window.addEventListener('beforeunload', beforeLeave);
    return () => window.removeEventListener('beforeunload', beforeLeave);
  }, [dirty, draftKey, fields]);

  async function save() {
    if (busy) return false;
    setBusy(true);
    setError('');
    try {
      const result = await api<Topic>(`/doubao/topics/${topic.project_id}`, 'PATCH', { revision: topic.revision, details: fields });
      try { sessionStorage.removeItem(draftKey); } catch { /* server already saved the draft */ }
      update(result);
      setFields(result.details);
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function move(next: () => void) {
    if (!busy && (!dirty || await save())) next();
  }

  function copyBrief() {
    const brief = [
      `选题\n${topic.title}`, topic.source_url && `参考\n${topic.source_url}`,
      `我新增的结果\n${fields.originality || '待验证'}`, `我的本机实测\n${fields.test_result || '待跑通'}`,
      fields.shooting_plan && `拍摄计划\n${fields.shooting_plan}`,
      '请先指出这条能拍到的原创差异，给出约30秒的口播和镜头清单。前三秒展示结果，接着交代输入、电脑版豆包「工作」的关键操作和核对结果。待实测的数据留空。',
      `发布文案自带两个话题\n${tags}`,
    ].filter(Boolean).join('\n');
    void copyPlain(brief, notify, '已复制给 Codex 的制作指令');
  }

  const usersPerHour = fields.new_users !== null && fields.minutes ? fields.new_users * 60 / fields.minutes : null;
  const conversion = fields.new_users !== null && fields.plays ? fields.new_users * 1000 / fields.plays : null;
  const netHourly = fields.amount !== null && fields.cost !== null && fields.minutes ? (fields.amount - fields.cost) * 60 / fields.minutes : null;

  return <form className="cpa-panel cpa-editor" onSubmit={async e => { e.preventDefault(); if (await save()) notify('已保存选题进度'); }}>
    <div className="cpa-between">
      <button className="button" type="button" onClick={() => void move(back)} disabled={busy}><ArrowLeft size={15}/>返回选题</button>
      <span className="cpa-status">{stage(fields)}</span>
    </div>
    <h2>{topic.title}</h2>
    {topic.source_url && <a className="cpa-link" target="_blank" rel="noreferrer" href={topic.source_url}>打开选题来源 <ExternalLink size={13}/></a>}
    <section className="cpa-section">
      <h3>选题与本机实测</h3>
      <label className="field">我的原创增量<textarea rows={2} maxLength={3000} value={fields.originality} onChange={e => change('originality', e.target.value)} placeholder="这一条会给观众看一个什么新结果？"/></label>
      <label className="field">实测输入与结果<textarea rows={3} maxLength={5000} value={fields.test_result} onChange={e => change('test_result', e.target.value)} placeholder="记录自己的输入、豆包实际跑出的成果，以及怎么确认它跑对了。"/></label>
    </section>
    <section className="cpa-section">
      <div className="cpa-between"><h3>拍摄</h3><button className="button" type="button" onClick={copyBrief}><Clipboard size={14}/>复制制作指令</button></div>
      <p className="muted">前 3 秒给结果，然后拍输入、豆包工作里的关键一步和成果验证。</p>
      <label className="field">拍摄清单<textarea rows={3} maxLength={5000} value={fields.shooting_plan} onChange={e => change('shooting_plan', e.target.value)} placeholder="结果画面、录屏步骤、需要外拍的镜头"/></label>
      <div className="cpa-between">
        <label className="cpa-check"><input type="checkbox" checked={fields.filmed} onChange={e => change('filmed', e.target.checked)}/>成片已完成</label>
        <button className="button" type="button" onClick={() => void move(openScript)} disabled={busy}><FilePenLine size={14}/>打开口播稿</button>
      </div>
    </section>
    <section className="cpa-section">
      <div className="cpa-between"><h3>发布与神图回填</h3><button className="button" type="button" onClick={() => void copyPlain(tags, notify, '已复制两个话题')}><Clipboard size={14}/>复制双标签</button></div>
      <p className="cpa-tags">{tags}</p>
      <label className="field">已发布的抖音作品链接<input value={fields.published_url} maxLength={2000} onChange={e => setFields(value => ({ ...value, published_url: e.target.value, reported: false }))} placeholder="粘贴作品链接或抖音分享文案"/></label>
      <div className="cpa-between">
        <label className="cpa-check"><input type="checkbox" disabled={!fields.published_url.trim()} checked={fields.reported} onChange={e => change('reported', e.target.checked)}/>已在神图回填此链接</label>
        {topic.reported_at && fields.reported && <small>回填记录 {dateText(topic.reported_at)}</small>}
      </div>
    </section>
    <section className="cpa-section">
      <h3>结算与复盘</h3>
      <div className="cpa-numbers">{numericFields.map(([key, label, min, step, max]) => <label className="field" key={key}>{label}
        <input type="number" min={min} max={max} step={step} value={fields[key] ?? ''} onChange={e => change(key, Number.isFinite(e.target.valueAsNumber) ? e.target.valueAsNumber : null)}/>
      </label>)}</div>
      <div className="cpa-review">
        {usersPerHour !== null && <span><b>{usersPerHour.toFixed(1)}</b> 拉新 / 制作小时</span>}
        {conversion !== null && <span><b>{conversion.toFixed(1)}</b> 拉新 / 千次播放</span>}
        {netHourly !== null && <span><b>¥{netHourly.toFixed(2)}</b> 净收益 / 制作小时</span>}
      </div>
    </section>
    {error && <p className="cpa-error" role="alert">{error}</p>}
    <div className="cpa-save"><button className="button primary" type="submit" disabled={busy || !dirty}>{busy ? '正在保存…' : '保存进度'}</button></div>
  </form>;
}

export default function DoubaoTopics({ notify, reload }: { notify: Notice; reload: () => void }) {
  const [state, setState] = useState<RankState>();
  const [rankDays, setRankDays] = useState<RankDays>(1);
  const [error, setError] = useState('');
  const [jobId, setJobId] = useState('');
  const [queueing, setQueueing] = useState(false);
  const [progress, setProgress] = useState('');
  const [view, setView] = useState<View>('ranking');
  const [onlyHigh, setOnlyHigh] = useState(false);
  const [topics, setTopics] = useState<Topic[]>([]);
  const [topicError, setTopicError] = useState('');
  const [adding, setAdding] = useState(false);
  const [saving, setSaving] = useState(false);
  const [title, setTitle] = useState('');
  const [source, setSource] = useState('');
  const [selected, setSelected] = useState('');
  const [writing, setWriting] = useState(false);

  useEffect(() => {
    let live = true;
    api<RankState>(`/doubao/ranking?days=${rankDays}`).then(result => {
      if (!live) return;
      setState(result);
      if (result.latest_job && activeJob(result.latest_job)) {
        setJobId(result.latest_job.id);
        setProgress(result.latest_job.message);
      } else if (result.latest_job && ['failed', 'attention', 'cancelled'].includes(result.latest_job.status)) {
        setError(result.latest_job.message);
      }
    }).catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [rankDays]);

  useEffect(() => {
    let live = true;
    api<Topic[]>('/doubao/topics').then(result => { if (live) setTopics(result); })
      .catch(e => { if (live) setTopicError(e.message); });
    return () => { live = false; };
  }, []);

  useEffect(() => {
    if (!jobId) return;
    let live = true;
    let timer = 0;
    let failures = 0;
    async function poll() {
      try {
        const job = await api<Job>(`/jobs/${jobId}`);
        if (!live) return;
        setProgress(job.message);
        if (activeJob(job)) {
          failures = 0;
          timer = window.setTimeout(poll, 850);
          return;
        }
        const result = await api<RankState>(`/doubao/ranking?days=${rankDays}`);
        if (!live) return;
        setState(result);
        if (job.status !== 'succeeded') setError(job.message);
        setJobId('');
        reload();
      } catch (e) {
        if (!live) return;
        if (++failures < 3) timer = window.setTimeout(poll, 1500);
        else { setError((e as Error).message); setJobId(''); }
      }
    }
    void poll();
    return () => { live = false; window.clearTimeout(timer); };
  }, [jobId, rankDays, reload]);

  async function refreshRank() {
    if (jobId || queueing) return;
    setQueueing(true);
    setError('');
    setProgress('正在提交实时查询…');
    try {
      const job = await api<{ job_id: string }>('/jobs', 'POST', { kind: 'doubao_rank', payload: { days: rankDays } });
      setJobId(job.job_id);
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setQueueing(false);
    }
  }

  function updateTopic(topic: Topic) {
    setTopics(list => [topic, ...list.filter(item => item.project_id !== topic.project_id)]);
  }

  function openTopic(id: string) {
    setSelected(id);
    setWriting(false);
    setView('topics');
  }

  async function saveTopic(input: { title: string; video_id?: string; source_url?: string }) {
    if (saving) return;
    setSaving(true);
    setTopicError('');
    try {
      const topic = await api<Topic>('/doubao/topics', 'POST', input);
      updateTopic(topic);
      openTopic(topic.project_id);
      setAdding(false);
      setTitle('');
      setSource('');
      notify('已加入豆包工作台选题');
      reload();
    } catch (e) {
      setTopicError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const rank = state?.days === rankDays ? state.ranking : undefined;
  const tags = state?.tags.map(tag => `#${tag}`).join(' ') ?? '';
  const list = rank?.items.filter(item => !onlyHigh || item.likes > 50_000) ?? [];
  const topic = topics.find(item => item.project_id === selected);
  const updating = Boolean(jobId || queueing);
  const websiteSearch = `https://www.douyin.com/search/${encodeURIComponent(tags)}?type=video`;
  const videosWithTopics = new Map(topics.map(item => [item.video_id, item.project_id]));

  function addManual(e: FormEvent) {
    e.preventDefault();
    void saveTopic({ title: title.trim(), source_url: source.trim() });
  }

  return <div className="cpa-page">
    <section className="page-heading cpa-heading">
      <div><h1>豆包工作台选题</h1>{tags && <p className="cpa-tags">{tags}</p>}</div>
      {view === 'ranking' && <div className="cpa-refresh">
        <button className="button primary" type="button" disabled={updating || (!rank && !error)} onClick={() => void refreshRank()}>
          <RefreshCw size={17} className={updating ? 'spin' : ''}/>{updating ? '正在刷新…' : '刷新点赞榜'}
        </button>
        {state && <small>本次最多 {state.max_pages} 页 · 每页约 ¥{state.price_per_page.toFixed(2)}</small>}
      </div>}
    </section>
    {(!topic || view === 'ranking') && <nav className="cpa-tabs" aria-label="豆包工作台栏目">
      <button type="button" className={`button ${view === 'ranking' ? 'cpa-tab-active' : ''}`} aria-pressed={view === 'ranking'} onClick={() => setView('ranking')}>点赞榜</button>
      <button type="button" className={`button ${view === 'topics' ? 'cpa-tab-active' : ''}`} aria-pressed={view === 'topics'} onClick={() => setView('topics')}>制作跟进{topics.length > 0 && ` · ${topics.length}`}</button>
    </nav>}
    {view === 'ranking' ? <>
      {updating && <p className="cpa-progress" role="status">{progress || '等待查询开始…'}</p>}
      {(error || rank?.warning) && !updating && <p className="cpa-error" role="alert">{error || rank?.warning} {tags && <a className="cpa-link" href={websiteSearch} target="_blank" rel="noreferrer">打开抖音搜索 <ExternalLink size={13}/></a>}</p>}
      {topicError && <p className="cpa-error" role="alert">{topicError}</p>}
      <section className="cpa-panel cpa-rank">
        <div className="cpa-between cpa-rank-head">
          <div>
            <h2>{rank?.source === 'local' ? '本机历史样本' : '双标签点赞榜'}</h2>
            {rank && <p className="muted">{rank.source === 'live' ? `采集 ${dateText(rank.sampled_at)} · 查询 ${rank.pages} 页` : '点击「刷新点赞榜」获取最新数据'} · {list.length} 条{rank.has_more ? ' · 搜索还有其他结果' : ''}</p>}
          </div>
          <label className="cpa-check"><input type="checkbox" checked={onlyHigh} onChange={e => setOnlyHigh(e.target.checked)}/>只看超过 5 万赞</label>
        </div>
        <div className="cpa-rank-windows" role="group" aria-label="作品发布时间">
          {rankWindows.map(({ days, label }) => <button key={days} type="button"
            className={`button ${rankDays === days ? 'cpa-tab-active' : ''}`} aria-pressed={rankDays === days}
            disabled={updating} onClick={() => { if (days !== rankDays) { setError(''); setRankDays(days); } }}>
            最近 {label}
          </button>)}
        </div>
        {list.length ? <ol className="cpa-results">{list.map((item, index) => {
          const saved = videosWithTopics.get(item.id);
          return <li key={item.id} className="cpa-result">
            <span className="cpa-rank-number" aria-label={`第 ${index + 1} 名`}>{index + 1}</span>
            <a className="cpa-cover" href={item.url} target="_blank" rel="noreferrer" aria-label={`播放 ${item.title}`}>
              <CoverImage id={item.id} cover={item.cover}/><CoverPlayHint/><CoverDuration duration={item.duration}/>
            </a>
            <div className="cpa-result-text">
              <a className="cpa-result-title" href={item.url} target="_blank" rel="noreferrer" title={item.title}>{item.title}</a>
              <p>{item.author && `${item.author} · `}发布 {dateText(item.published_at)}{rank?.source === 'local' ? ` · 采样 ${dateText(item.metrics_at)}` : ''}</p>
              <small>评论 {fmtNumber(item.comments)}　收藏 {fmtNumber(item.favorites)}　分享 {fmtNumber(item.shares)}</small>
            </div>
            <div className="cpa-result-actions">
              <span className="cpa-likes" title={`单条作品 ${numberText(item.likes)} 赞`}>{numberText(item.likes)} <small>赞</small></span>
              {saved ? <button className="button" type="button" onClick={() => openTopic(saved)}><Check size={14}/>打开选题</button> :
                <button className="button" type="button" disabled={saving} onClick={() => void saveTopic({ video_id: item.id, title: (item.title.split(/[\n#]/)[0].trim() || item.title).slice(0, 100) })}><Plus size={14}/>加入选题</button>}
            </div>
          </li>;
        })}</ol> : <p className="cpa-empty">{!rank ? error ? '暂时无法读取榜单。' : '正在读取榜单…' : onlyHigh ? '所选时段暂无超过 5 万赞的样本。' : '所选时段暂无同时带两个话题的视频。'}</p>}
      </section>
    </> : topic ? writing ? <DouyinProject id={topic.project_id} onBack={() => { setWriting(false); void api<Topic[]>('/doubao/topics').then(setTopics).catch(e => notify(e.message, true)); }} openingSeconds={3} manual/> :
      <TopicEditor key={topic.project_id} topic={topic} tags={tags} notify={notify} update={updateTopic} back={() => setSelected('')} openScript={() => setWriting(true)}/> :
    <section className="cpa-panel">
      <div className="cpa-between"><h2>制作跟进</h2><button className="button primary" type="button" onClick={() => setAdding(value => !value)}><Plus size={16}/>新建选题</button></div>
      {topicError && <p className="cpa-error" role="alert">{topicError}</p>}
      {adding && <form onSubmit={addManual} className="cpa-new">
        <label className="field">选题名<input required value={title} maxLength={220} onChange={e => setTitle(e.target.value)} placeholder="例如 开剪前先查漏件"/></label>
        <label className="field">来源链接（选填）<input type="url" value={source} maxLength={1600} onChange={e => setSource(e.target.value)} placeholder="抖音、GitHub 或其他公开参考"/></label>
        <button className="button primary" type="submit" disabled={saving || !title.trim()}>{saving ? '正在创建…' : '创建选题'}</button>
      </form>}
      {topics.length ? <ul className="cpa-topic-list">{topics.map(item => <li key={item.project_id}>
        <button type="button" className="cpa-topic-row" onClick={() => openTopic(item.project_id)}>
          <span>{item.title}</span><span className="cpa-status">{stage(item.details)}</span>
        </button>
      </li>)}</ul> : !adding && <p className="cpa-empty">从榜单加入一条参考，或新建你自己的选题。</p>}
    </section>}
  </div>;
}
