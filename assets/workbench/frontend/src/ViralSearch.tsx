import { useEffect, useState, type FormEvent } from "react";
import { ExternalLink, Search } from "lucide-react";
import { api, fmtFullDate } from "./api";

type Hit = {
  id: string;
  title: string;
  author: string;
  url: string;
  published_at: string;
  likes: number | null;
  comments: number | null;
  favorites: number | null;
  shares: number | null;
  saved: boolean;
};

type SearchJob = {
  id: string;
  status: string;
  message: string;
  progress: number;
  payload: { prompt: string };
  result: {
    days: number;
    min_likes: number;
    keywords: string[];
    failed_keywords: { keyword: string; message: string }[];
    sampled_at: string;
    matched_count: number;
    qualified_count: number;
    items: Hit[];
  } | null;
};

const count = (value: number | null) => value == null ? "—" : value.toLocaleString("zh-CN");
const getJob = (id: string) => api<SearchJob>("/jobs/" + id);

export default function ViralSearch({ price, defaultLikes, open, reload }: {
  price?: number;
  defaultLikes: number;
  open: (id: string) => void;
  reload: () => void;
}) {
  const [prompt, setPrompt] = useState("");
  const [job, setJob] = useState<SearchJob | null>(null);
  const [pending, setPending] = useState(true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState("");
  const activeId = job && ["queued", "running"].includes(job.status) ? job.id : null;

  useEffect(() => {
    let current = true;
    api<{ job: SearchJob | null }>("/viral-search/latest")
      .then(({ job: latest }) => {
        if (!current) return;
        setJob(latest);
        if (latest) setPrompt(text => text || latest.payload.prompt);
      })
      .catch(e => { if (current) setError(e.message); })
      .finally(() => { if (current) setPending(false); });
    return () => { current = false; };
  }, []);

  useEffect(() => {
    const id = activeId;
    if (!id) return;
    let current = true;
    let timer = 0;
    async function poll() {
      try {
        const next = await getJob(id!);
        if (!current) return;
        setJob(next);
        setError("");
        if (!["queued", "running"].includes(next.status)) return;
      } catch (e) {
        if (!current) return;
        setError((e as Error).message);
      }
      timer = window.setTimeout(poll, 2000);
    }
    timer = window.setTimeout(poll, 1000);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [activeId]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError("");
    try {
      const { job_id } = await api<{ job_id: string }>("/jobs", "POST", {
        kind: "viral_search",
        payload: { prompt },
      });
      setJob(await getJob(job_id));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  }

  async function cancel() {
    if (!activeId) return;
    try {
      await api("/jobs/" + activeId + "/cancel", "POST", {});
      setJob(await getJob(activeId));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function save(video: Hit) {
    if (!job) return;
    setSaving(video.id);
    setError("");
    try {
      await api("/viral-search/" + job.id + "/videos/" + video.id + "/save", "POST", {});
      setJob(await getJob(job.id));
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving("");
    }
  }

  const result = job?.result;
  const hits = result?.items.filter(video => video.likes != null && video.likes >= result.min_likes) ?? [];
  const other = result?.items.filter(video => video.likes == null || video.likes < result.min_likes) ?? [];

  function resultsList(videos: Hit[]) {
    return <ol className="viral-search-results">{videos.map(video => (
      <li key={video.id}>
        <div className="viral-result-copy">
          <strong>{video.title.split(/[#＃]/, 1)[0].trim() || video.title}</strong>
          <p>{video.author || "作者未知"} · {fmtFullDate(video.published_at)}</p>
          <p>点赞 <b>{count(video.likes)}</b> · 收藏 {count(video.favorites)} · 评论 {count(video.comments)} · 分享 {count(video.shares)}</p>
        </div>
        <div className="viral-result-actions">
          <a className="button" href={video.url} target="_blank" rel="noopener noreferrer">看原视频 <ExternalLink size={14}/></a>
          {video.saved
            ? <button className="button" type="button" onClick={() => open(video.id)}>看文稿</button>
            : <button className="button" type="button" disabled={!!saving || pending || !!activeId}
                onClick={() => void save(video)}>{saving === video.id ? "保存中…" : "加入备选"}</button>}
        </div>
      </li>
    ))}</ol>;
  }

  return <div className="modal-content viral-search">
    <form onSubmit={submit}>
      <input aria-label="用一句话描述要找的视频" placeholder="例如：找最近一周 Gemini Neon 或谷歌反重力的爆款"
        maxLength={300} value={prompt} onChange={e => setPrompt(e.target.value)} />
      <button className="button primary" type="submit" disabled={pending || !!activeId || !!saving || prompt.trim().length < 2}>
        <Search size={16}/>找爆款
      </button>
    </form>
    <p className="viral-search-meta">抖音 · 默认近7天、{count(defaultLikes)}赞起 · DeepSeek 解析，最多5次 TikHub 搜索{price != null && <>（搜索最多约 ¥{price.toFixed(2)}，另计模型费用）</>}</p>
    {error && <p role="alert">{error}</p>}
    {activeId && job && <div className="viral-search-status" role="status">
      <span>{job.message || "搜索已排队"}{job.progress > 0 && <> · {job.progress}%</>}</span>
      <button className="button" type="button" onClick={() => void cancel()}>取消搜索</button>
    </div>}
    {job && !activeId && !result && <p role="status">{job.message}</p>}
    {result && <div className="viral-search-output">
      <p className="viral-search-meta">近{result.days}天 · {count(result.min_likes)}赞起 · 搜索词 {result.keywords.join("、")}</p>
      <p className="viral-search-meta">搜索首屏去重后 {result.matched_count} 条相关视频，{result.qualified_count} 条达标。采样 {fmtFullDate(result.sampled_at)}。</p>
      {result.failed_keywords.map(item => <p className="viral-search-meta" key={item.keyword}>{item.keyword}：{item.message}</p>)}
      {hits.length ? resultsList(hits) : <p>{result.failed_keywords.length === result.keywords.length ? "本轮关键词均未搜索成功。" : "本轮样本里没有达到点赞门槛的视频。"}</p>}
      {other.length > 0 && <details>
        <summary>查看未达标候选（{other.length} 条）</summary>
        {resultsList(other)}
      </details>}
    </div>}
  </div>;
}
