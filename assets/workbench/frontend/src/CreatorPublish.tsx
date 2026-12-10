import { useEffect, useState, type FormEvent } from 'react';
import { Send } from 'lucide-react';
import { api, fmtFullDate } from './api';

const base = '/douyin/creator';
type Account = { handle: string; name: string };
type Copy = { title: string; description: string; tags: string[] };
type Draft = { id: string; handle: string; video: { name: string; size: number; duration: number }; copy: Copy };
type Run = { id: string; handle: string; title: string; state: string; message: string; updated_at: string };
type Dashboard = { accounts: Account[]; runs: Run[] };

function browser<T>(action: string, payload?: unknown) {
  return new Promise<T>((resolve, reject) => {
    const id = crypto.randomUUID();
    const timer = window.setTimeout(() => {
      window.removeEventListener('message', receive);
      reject(new Error('发布组件未响应。请在本机浏览器重新加载工作台的浏览器扩展，再刷新此页。'));
    }, 42000);
    function receive(e: MessageEvent) {
      if (e.source !== window || e.origin !== location.origin ||
          e.data?.source !== 'AIWorkbenchEdge' || e.data?.type !== 'creator-result' || e.data?.id !== id) return;
      window.clearTimeout(timer);
      window.removeEventListener('message', receive);
      if (e.data.ok) resolve(e.data.result as T);
      else reject(new Error(e.data.message || '创作者中心未完成当前操作'));
    }
    window.addEventListener('message', receive);
    window.postMessage({ source: 'AIWorkbenchApp', type: 'creator', action, id, payload }, location.origin);
  });
}

export default function CreatorPublish() {
  const [data, setData] = useState<Dashboard>({ accounts: [], runs: [] });
  const [handle, setHandle] = useState('');
  const [path, setPath] = useState('');
  const [transcript, setTranscript] = useState('');
  const [draft, setDraft] = useState<Draft>();
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [tags, setTags] = useState('');
  const [visibility, setVisibility] = useState('公开');
  const [aiLabel, setAiLabel] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [ready, setReady] = useState(false);

  async function refresh() {
    try {
      const next = await api<Dashboard>(base);
      setData(next);
      setHandle(previous => previous || next.accounts[0]?.handle || '');
    } catch (e) {
      setError((e as Error).message);
    }
  }

  useEffect(() => {
    const receive = (e: MessageEvent) => {
      if (e.source === window && e.origin === location.origin && e.data?.source === 'AIWorkbenchEdge'
          && e.data?.type === 'creator-ready') setReady(true);
    };
    window.addEventListener('message', receive);
    window.postMessage({ source: 'AIWorkbenchApp', type: 'creator-probe' }, location.origin);
    void refresh();
    const timer = window.setInterval(() => void refresh(), 3500);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('message', receive);
    };
  }, []);

  async function action(label: string, work: () => Promise<void>) {
    setError('');
    setBusy(label);
    try { await work(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(''); }
  }

  function remember() {
    void action('正在识别当前浏览器的抖音号…', async () => {
      const account = await browser<Account>('account');
      await api<Account>(base + '/accounts', 'POST', account);
      await refresh();
      setHandle(account.handle);
      setDraft(undefined);
    });
  }

  function prepare(event: FormEvent) {
    event.preventDefault();
    void action('正在读取成片并生成投稿素材…', async () => {
      const next = await api<Draft>(base + '/drafts', 'POST', { handle, path, transcript });
      setDraft(next);
      setTitle(next.copy.title);
      setDescription(next.copy.description);
      setTags(next.copy.tags.map(t => '#' + t).join(' '));
      setAccepted(false);
    });
  }

  function publish(event: FormEvent) {
    event.preventDefault();
    if (!draft || !accepted || !ready) return;
    const mode = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('data-mode');
    if (!mode) return;
    void action('正在确认投稿文件与浏览器账号…', async () => {
      const account = await browser<Account>('account');
      if (account.handle.toLowerCase() !== draft.handle) {
        throw new Error('当前浏览器登录的是 @' + account.handle + '。请在目标账号已登录的浏览器中打开工作台。');
      }
      const run = await api<{id: string; token: string; handle: string}>(base + '/drafts/' + draft.id + '/confirm', 'POST', {
        title, description, tags: tags.split(/[\s、,，]+/).filter(Boolean), visibility, ai_label: aiLabel, mode,
      });
      try {
        await browser('submit', run);
        setDraft(undefined);
      } finally { await refresh(); }
    });
  }

  return <div className="dy-stack">
    <section className="dy-panel">
      <h2><Send size={20}/> 成片投稿</h2>
      {!ready && <p className="muted">自动投稿需要新版浏览器扩展。更新后刷新本页。<a href="/api/connections/edge/extension.zip" download>下载扩展 1.1.0</a></p>}
      <form className="dy-form" onSubmit={prepare}>
        <fieldset disabled={Boolean(busy) || Boolean(draft)}>
          <div className="dy-form-grid">
            <label className="field">发布账号<select required value={handle} onChange={e => setHandle(e.target.value)}>
              <option value="">请选择账号</option>
              {data.accounts.map(a => <option key={a.handle} value={a.handle}>{a.name} @{a.handle}</option>)}
            </select></label>
            <div className="dy-actions"><button className="button" type="button" disabled={!ready} onClick={remember}>添加当前登录的账号</button></div>
          </div>
          <label className="field">成片本地路径<input required maxLength={1024} value={path} onChange={e => setPath(e.target.value)} placeholder="复制成片的完整文件地址"/></label>
          <details><summary>已有逐字稿或内容概要</summary><textarea aria-label="逐字稿或内容概要" rows={4} maxLength={16000} value={transcript} onChange={e => setTranscript(e.target.value)}/></details>
          <div className="dy-actions"><button className="button primary" type="submit" disabled={!handle}>生成封面、主题、简介和话题</button></div>
        </fieldset>
      </form>
      {draft && <form className="dy-form" onSubmit={publish}>
        <fieldset disabled={Boolean(busy)}>
          <h3>{data.accounts.find(a => a.handle === draft.handle)?.name} @{draft.handle}</h3>
          <p className="muted">{draft.video.name} · {draft.video.duration} 秒 · {(draft.video.size / 1024 ** 2).toFixed(1)} MiB</p>
          <div className="dy-form-grid creator-publish-covers">
            {(['landscape', 'portrait'] as const).map(key => <img key={key}
              src={'/api' + base + '/drafts/' + draft.id + '/' + key} alt={key === 'landscape' ? '横封面 4:3' : '竖封面 3:4'}/>)}
          </div>
          <label className="field">作品主题<input required maxLength={30} value={title} onChange={e => {setTitle(e.target.value);setAccepted(false);}}/></label>
          <label className="field">作品简介<textarea required maxLength={850} rows={4} value={description} onChange={e => {setDescription(e.target.value);setAccepted(false);}}/></label>
          <label className="field">作品话题<input required value={tags} onChange={e => {setTags(e.target.value);setAccepted(false);}}/></label>
          <label className="field">可见范围<select value={visibility} onChange={e => {setVisibility(e.target.value);setAccepted(false);}}>
            {['公开','好友可见','仅自己可见'].map(v => <option key={v}>{v}</option>)}
          </select></label>
          <label className="check-line dy-check"><input type="checkbox" checked={aiLabel} onChange={e => {setAiLabel(e.target.checked);setAccepted(false);}}/>添加 AI 生成声明</label>
          <label className="check-line dy-check"><input type="checkbox" checked={accepted} onChange={e => setAccepted(e.target.checked)}/>我已核对目标账号、成片、封面、文案和可见范围</label>
          <div className="dy-actions">
            <button className="button" data-mode="draft" type="submit" disabled={!ready || !accepted}>上传并暂存</button>
            <button className="button primary" data-mode="publish" type="submit" disabled={!ready || !accepted}>确认并提交抖音审核</button>
            <button className="button" type="button" onClick={() => setDraft(undefined)}>返回编辑</button>
          </div>
        </fieldset>
      </form>}
      {busy && <p role="status">{busy}</p>}
      {error && <p className="dy-error" role="alert">{error}</p>}
    </section>
    {data.runs.length > 0 && <section className="dy-panel">
      <h3>投稿记录</h3>
      {data.runs.map(run => <article className="dy-panel" key={run.id}>
        <strong>{run.title} · @{run.handle}</strong>
        <p>{run.message}</p><small>{fmtFullDate(run.updated_at)}</small>
        {run.state === 'drafted' && <p><a href="https://creator.douyin.com/creator-micro/content/upload" target="_blank" rel="noreferrer">在目标账号打开创作者中心，继续编辑</a></p>}
      </article>)}
    </section>}
  </div>;
}
