import { createElement, useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowUpRight, BookOpen } from 'lucide-react';
import { api, fmtFullDate } from './api';
import { GitHubPitch, GitHubStats, SkillBadge, type GitHubMetrics, type GitHubRecommendation } from './GitHubHotspotMeta';

export type ChinesePreview = { summary: string; reason: string };

type ReadmeNode = string | [string, ReadmeNode[]];

type Reading = {
  preview: ChinesePreview | null;
  document: { status: 'ready'; nodes: ReadmeNode[]; read_at: string } |
    { status: 'unavailable'; message: string } | null;
  job: { status: string; progress: number; message: string } | null;
};

const readmeTags = new Set(
  'p h1 h2 h3 h4 h5 h6 ul ol li pre code table thead tbody tfoot tr th td blockquote strong em b i s del kbd sub sup details summary br hr span'.split(' '),
);
const elementChildrenOnly = new Set(['table', 'thead', 'tbody', 'tfoot', 'tr', 'ol', 'ul']);

function readmeNodes(nodes: ReadmeNode[], parent?: string) {
  return nodes.map((node, index): React.ReactNode => {
    if (typeof node === 'string') {
      return parent && elementChildrenOnly.has(parent) && !node.trim() ? null : node;
    }
    const [originalTag, children] = node;
    if (!readmeTags.has(originalTag)) return null;
    const tag = originalTag === 'h1' ? 'h2' : originalTag;
    if (tag === 'br' || tag === 'hr') return createElement(tag, { key: index });
    const element = createElement(tag, tag === 'details' ? { key: index, open: true } : { key: index },
      readmeNodes(children, tag));
    return tag === 'table' ? <div key={index} className="ai-hotspot-table-scroll">{element}</div> : element;
  });
}

export default function GitHubHotspotReader({ day, identity, title, url, initial, metrics, recommendation, onBack }: {
  day: string;
  identity: string;
  title: string;
  url: string | null;
  initial: ChinesePreview | null;
  metrics?: GitHubMetrics;
  recommendation?: GitHubRecommendation | null;
  onBack: () => void;
}) {
  const [reading, setReading] = useState<Reading | null>(null);
  const [networkError, setNetworkError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const path = '/ai-hotspots/github?' + new URLSearchParams({ date: day, identity }).toString();

  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: 'center' });
  }, []);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    setNetworkError('');
    const poll = async (first = false) => {
      try {
        let data = await api<Reading>(path, first && attempt ? 'POST' : 'GET');
        if (!active) return;
        if (first && !attempt && !data.document && !data.job) data = await api<Reading>(path, 'POST');
        if (!active) return;
        setReading(data);
        if (!data.document && ['queued', 'running'].includes(data.job?.status ?? '')) {
          timer = setTimeout(poll, 1500);
        }
      } catch (err) {
        if (active) setNetworkError(err instanceof Error ? err.message : '暂时无法读取中文全文');
      }
    };
    void poll(true);
    return () => { active = false; clearTimeout(timer); };
  }, [path, attempt]);

  const preview = reading?.preview ?? initial;
  const content = reading?.document;
  const job = reading?.job;
  const failed = !!job && !['queued', 'running', 'succeeded'].includes(job.status);
  const error = networkError || (failed && !content ? job?.message : '');
  const retry = () => {
    setReading(previous => previous && { ...previous, job: null });
    setAttempt(previous => previous + 1);
  };

  return <section className="ai-hotspots">
    <button className="button ai-hotspot-back" type="button" onClick={onBack}>
      <ArrowLeft size={16}/> 返回每日 AI 热点
    </button>
    <article className="ai-hotspot-reader">
      <header className="ai-hotspot-reader-head">
        <p className="ai-hotspot-meta"><span>GitHub</span><span>中文阅读</span>{metrics?.skill && <SkillBadge/>}</p>
        <h1 ref={heading} tabIndex={-1}>{title}</h1>
        {metrics && <GitHubStats metrics={metrics}/>}
        {recommendation && <GitHubPitch recommendation={recommendation}/>} 
        {preview && <div className="ai-hotspot-reader-intro">
          <section><h2>项目说明</h2><p>{preview.summary}</p></section>
          <section className="ai-hotspot-reader-reason"><h2>推荐原因</h2><p>{preview.reason}</p></section>
        </div>}
      </header>
      <section className="ai-hotspot-reader-body" aria-labelledby="github-readme-heading">
        <header className="ai-hotspot-readme-heading">
          <BookOpen size={20}/><h2 id="github-readme-heading">README 中文全文</h2>
          {content?.status === 'ready' && <span>采集于 {fmtFullDate(content.read_at)}</span>}
        </header>
        {content?.status === 'ready' && <div className="ai-hotspot-readme">{readmeNodes(content.nodes)}</div>}
        {content?.status === 'unavailable' && <p className="ai-hotspot-empty">{content.message}</p>}
        {!content && (error ? <div className="ai-hotspot-state" role="alert">
          <span>{error}</span><button className="button" type="button" onClick={retry}>重试</button>
        </div> : <div className="ai-hotspot-progress" role="status">
          <span>{job?.status === 'queued' ? '已加入翻译队列' : job?.message || '正在准备中文全文，首次阅读需要翻译。'}</span>
          <progress value={job?.status === 'running' ? job.progress : undefined} max={100} aria-label="中文全文准备进度"/>
        </div>)}
      </section>
      {content?.status === 'ready' && url && <footer className="ai-hotspot-reader-footer">
        <a className="ai-hotspot-link" href={url} target="_blank" rel="noopener noreferrer">
          查看 GitHub 原文 <ArrowUpRight size={16}/>
        </a>
      </footer>}
    </article>
  </section>;
}

