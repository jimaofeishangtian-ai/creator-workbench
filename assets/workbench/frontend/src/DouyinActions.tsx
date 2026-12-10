import { useEffect, useState, type FormEvent } from 'react';
import { Bot, Code2, ExternalLink, FileCheck2, RefreshCw } from 'lucide-react';
import { api, fmtFullDate } from './api';

type FileInfo = { name: string; size: number };
type Plan = {
  account: string;
  video?: FileInfo;
  cover?: FileInfo;
  package?: FileInfo;
  duration?: number | null;
  caption?: string;
  visibility?: string;
  project_title?: string;
  duplicate?: boolean;
  scene_name?: string;
  mode?: string;
  profile?: string;
  work_title?: string;
  comment?: string;
  text?: string;
  agreement_url?: string;
};
export type Preview = { id: string; kind: string; plan: Plan };
type Receipt = {
  id: string; name: string; kind: string; account: string; title?: string;
  state: string; updated_at: string; message?: string; confirmed_work?: string; agreement_url?: string;
};
type Scene = { id: string; name: string; active: boolean; runtime: 'official' | 'custom' | null };
type Avatar = { exists: boolean | null; scenes: Scene[]; profile: string };
export type PreviewRequest = (kind: string, draft: object) => Promise<Preview>;
const routes = '/douyin/actions';
const labels: Record<string, string> = {
  publish: '确认并投稿', reply: '确认并发送回复', avatar_create: '确认创建分身',
  avatar_profile: '确认更新人设', avatar_scene: '确认场景变更',
  avatar_deploy: '确认上传并提交部署', avatar_agreement: '确认我已阅读并同意协议',
};
const modes: Record<string, string> = { official: '官方托管', custom: '自己写代码定制', close: '关闭' };
const visibility: Record<string, string> = { self: '仅自己可见', friends: '好友可见', public: '公开' };
const states: Record<string, string> = {
  running: '处理中', submitted: '已提交', unknown: '结果待核对', needs_review: '待核对',
  failed: '未完成', agreement: '待确认协议',
};
const deploymentStatus: Record<string, string> = {
  DEPLOYED: '已部署', BUILDING: '构建中', PENDING: '等待部署', DEPLOYING: '部署中', FAILED: '部署失败',
};
const avatarDraft = '你是我的抖音 AI 分身。你为 AI 自媒体创作者解答工具选择、内容选题、口播、录屏和剪辑工作流问题。先问清楚对方已有的工具和遇到的具体步骤，再用简短步骤和可验证的小例子回答。优先参考我公开发布的教程。没有依据时说明需要核对。课程价格、交付周期和一对一服务以我本人确认的信息为准。';

export function requestPreview(kind: string, draft: object) {
  return api<Preview>(routes + '/' + kind, 'POST', draft);
}

function describeFile(file: FileInfo) {
  return file.name + ' · ' + (file.size / 1024 / 1024).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + ' MB';
}

export function ActionPreview({ preview, onCancel, onFinish }: {
  preview: Preview; onCancel: () => void; onFinish: (receipt: Receipt) => void;
}) {
  const [accepted, setAccepted] = useState(false);
  const [duplicate, setDuplicate] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const value = preview.plan;
  async function confirm() {
    setWorking(true);
    setError('');
    try {
      const result = await api<Receipt>(routes + '/' + preview.id + '/confirm', 'POST', { accepted: true, duplicate_confirmed: duplicate });
      onFinish(result);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setWorking(false);
    }
  }
  return <section className="dy-confirm" aria-label="核对抖音操作">
    <h3><FileCheck2 size={18}/> 核对抖音操作</h3>
    <p>目标账号　<strong>{value.account}</strong></p>
    {value.video && <p>成片　{describeFile(value.video)}{value.duration == null ? ' · 时长待核验' : ' · ' + value.duration + ' 秒'}</p>}
    {value.video && <p>封面　{value.cover ? describeFile(value.cover) : '由抖音选取视频封面'}</p>}
    {value.video && <details className="dy-evidence">
      <summary>查看这次选中的文件</summary>
      <div className="dy-file-previews">
        <a href={'/api' + routes + '/' + preview.id + '/file/video'} target="_blank" rel="noreferrer">打开成片预览</a>
        {value.cover && <img src={'/api' + routes + '/' + preview.id + '/file/cover'} alt="本次投稿封面" loading="lazy"/>}
      </div>
    </details>}
    {value.visibility && <p>可见范围　{visibility[value.visibility]}</p>}
    {value.project_title && <p>关联项目　{value.project_title}</p>}
    {value.caption && <div><strong>最终文案与话题</strong><p className="dy-multiline">{value.caption}</p></div>}
    {value.scene_name && value.mode && <p>场景　{value.scene_name} · {modes[value.mode]}</p>}
    {value.profile && <div><strong>分身人设</strong><p className="dy-multiline">{value.profile}</p></div>}
    {value.package && <p>自建代码包　{describeFile(value.package)}</p>}
    {value.work_title && <p>目标作品　{value.work_title}</p>}
    {value.comment && <p>原评论　{value.comment}</p>}
    {value.text && <div><strong>要发送的回复</strong><p className="dy-multiline">{value.text}</p></div>}
    {value.agreement_url && <p><a href={value.agreement_url} target="_blank" rel="noreferrer">打开抖音分身创建协议 <ExternalLink size={14}/></a></p>}
    {value.duplicate && <label className="check-line dy-check">
      <input type="checkbox" checked={duplicate} disabled={working} onChange={e => setDuplicate(e.target.checked)}/>
      我确认近期已有相同文案，仍要按这份预览投稿
    </label>}
    <label className="check-line dy-check"><input type="checkbox" checked={accepted} disabled={working} onChange={e => setAccepted(e.target.checked)}/>
      {value.agreement_url ? '我已阅读并同意这份协议' : '我已核对账号和内容'}
    </label>
    {error && <p className="dy-error" role="alert">{error}</p>}
    <div className="dy-actions">
      <button type="button" className="button primary" disabled={working || !accepted || (value.duplicate === true && !duplicate)}
        onClick={() => void confirm()}>{working ? '抖音处理中…' : labels[preview.kind]}</button>
      <button type="button" className="button" disabled={working} onClick={onCancel}>取消</button>
    </div>
  </section>;
}

function History({ receipts, onUpdate, filter, onAgreement }: {
  receipts: Receipt[]; onUpdate: (receipt: Receipt) => void; filter: (row: Receipt) => boolean;
  onAgreement?: (receipt: Receipt) => void;
}) {
  const [checking, setChecking] = useState('');
  const [error, setError] = useState('');
  async function check(receipt: Receipt) {
    setChecking(receipt.id);
    setError('');
    try {
      onUpdate(await api<Receipt>(routes + '/' + receipt.id + '/check', 'POST', {}));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setChecking('');
    }
  }
  const filtered = receipts.filter(filter);
  if (!filtered.length) return null;
  return <section className="dy-panel">
    <h2>最近操作记录</h2>
    {error && <p className="dy-error" role="alert">{error}</p>}
    <ul className="dy-list">{filtered.map(row => <li key={row.id}>
      <div>
        <strong>{row.name} · {states[row.state] || row.state}</strong>
        <p>{row.account} · {fmtFullDate(row.updated_at)}{row.title && ' · ' + row.title}</p>
        {row.message && <p className="muted">{row.message}</p>}
        {row.confirmed_work && <a href={row.confirmed_work} target="_blank" rel="noreferrer">查看该作品 <ExternalLink size={14}/></a>}
        {row.agreement_url && onAgreement && <p><a href={row.agreement_url} target="_blank" rel="noreferrer">查看抖音协议</a>{' '}
          <button type="button" className="button" onClick={() => onAgreement(row)}>阅读后进行确认</button></p>}
      </div>
      {row.kind === 'publish' && ['running', 'submitted', 'unknown', 'needs_review'].includes(row.state) &&
        <button type="button" className="button" disabled={Boolean(checking)} onClick={() => void check(row)}>
          {checking === row.id ? '核对中…' : '核对作品'}</button>}
    </li>)}</ul>
  </section>;
}

function useActionFlow() {
  const [preview, setPreview] = useState<Preview>();
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    api<Receipt[]>(routes).then(items => { if (live) setReceipts(items); })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, []);
  function receive(receipt: Receipt) {
    setReceipts(items => [receipt, ...items.filter(row => row.id !== receipt.id)]);
  }
  async function prepare(kind: string, data: object) {
    setBusy(true);
    setError('');
    try {
      setPreview(await requestPreview(kind, data));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function finish(receipt: Receipt) {
    receive(receipt);
    setPreview(undefined);
  }
  return { preview, setPreview, receipts, receive, busy, error, prepare, finish };
}


export function DouyinAvatar() {
  const flow = useActionFlow();
  const [state, setState] = useState<Avatar>();
  const [profile, setProfile] = useState(avatarDraft);
  const [packagePath, setPackagePath] = useState('');
  const [template, setTemplate] = useState('');
  const [deployment, setDeployment] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');

  async function refresh() {
    setError('');
    setBusy('avatar');
    try {
      const next = await api<Avatar>('/douyin/avatar');
      setState(next);
      if (next.profile) setProfile(next.profile);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy('');
    }
  }
  async function getDeployment() {
    setError('');
    setBusy('deploy');
    try {
      const next = await api<{ status: string }>('/douyin/avatar/deployment');
      setDeployment(next.status);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy('');
    }
  }
  async function getTemplate() {
    setError('');
    setBusy('template');
    try {
      setTemplate((await api<{ url: string }>('/douyin/avatar/template')).url);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy('');
    }
  }
  const disabled = Boolean(busy || flow.busy || flow.preview);
  return <div className="dy-stack">
    <section className="dy-panel">
      <div className="dy-bar"><h2><Bot size={20}/> 抖音 AI 分身</h2>
        <button type="button" className="button" disabled={disabled} onClick={() => void refresh()}><RefreshCw size={15}/>
          {busy === 'avatar' ? '读取中…' : '读取分身状态'}</button>
      </div>
      <p className="muted">{state?.exists === true ? '本账号已有分身。' : state?.exists === false ? '本账号尚未创建分身。' : '先读取授权账号的分身和场景。'}</p>
      <label className="field">教程与课程常见问题的人设<textarea rows={6} maxLength={2000} value={profile}
        onChange={e => setProfile(e.target.value)} disabled={disabled}/></label>
      <button type="button" className="button primary" disabled={disabled || state?.exists == null || !profile.trim()}
        onClick={() => void flow.prepare(state?.exists ? 'avatar-profile' : 'avatar-create', { profile })}>
        {state?.exists ? '预览人设更新' : '预览创建分身'}
      </button>
      {state?.exists === true && <>
        <h3>抖音内的互动场景</h3>
        <ul className="dy-list">{state.scenes.map(scene => <li key={scene.id}>
          <div><strong>{scene.name}</strong><p className="muted">
            {scene.active ? '已开通 · ' + (scene.runtime ? modes[scene.runtime] : '运行方式待核对') : '待开通'}
          </p></div>
          <div className="dy-actions">
            {scene.runtime !== 'official' && <button type="button" className="button" disabled={disabled}
              onClick={() => void flow.prepare('avatar-scene', { scene: scene.id, mode: 'official' })}>官方托管</button>}
            {deployment === 'DEPLOYED' && scene.runtime !== 'custom' && <button type="button" className="button" disabled={disabled}
              onClick={() => void flow.prepare('avatar-scene', { scene: scene.id, mode: 'custom' })}>自己写代码定制</button>}
            {scene.active && <button type="button" className="button" disabled={disabled}
              onClick={() => void flow.prepare('avatar-scene', { scene: scene.id, mode: 'close' })}>关闭场景</button>}
          </div>
        </li>)}</ul>
      </>}
      <details className="dy-evidence"><summary><Code2 size={15}/> 自建代码与部署</summary>
          <div className="dy-form">
            <div className="dy-actions">
              <button type="button" className="button" disabled={disabled} onClick={() => void getTemplate()}>获取抖音代码模板</button>
              {template && <a href={template} target="_blank" rel="noreferrer">下载代码模板 <ExternalLink size={14}/></a>}
            </div>
            <label className="field">代码 ZIP 本地路径<input value={packagePath} maxLength={1024} disabled={disabled}
              onChange={e => setPackagePath(e.target.value)} placeholder="D:\抖音分身\agent.zip"/></label>
            <div className="dy-actions">
              <button type="button" className="button" disabled={disabled || state?.exists !== true || !packagePath.trim()}
                onClick={() => void flow.prepare('avatar-deploy', { package_path: packagePath })}>预览部署</button>
              <button type="button" className="button" disabled={disabled} onClick={() => void getDeployment()}>查询部署进度</button>
            </div>
            {deployment && <p role="status">{deploymentStatus[deployment] || deployment}</p>}
          </div>
      </details>
      {(error || flow.error) && <p className="dy-error" role="alert">{error || flow.error}</p>}
      {flow.preview && <ActionPreview key={flow.preview.id} preview={flow.preview} onCancel={() => flow.setPreview(undefined)} onFinish={flow.finish}/>}
    </section>
    <History receipts={flow.receipts} onUpdate={flow.receive} filter={row => row.kind.startsWith('avatar_')}
      onAgreement={row => { if (!disabled) void flow.prepare('avatar-agreement', { prior_id: row.id }); }}/>
  </div>;
}

