import { useEffect, useRef, useState } from 'react';
import { ArrowDownLeft, ArrowLeft, ArrowRight, ArrowUpRight, CalendarDays } from 'lucide-react';
import { api, fmtFullDate } from './api';
import GitHubHotspotReader, { type ChinesePreview } from './GitHubHotspotReader';
import { GitHubPitch, GitHubStats, SkillBadge, type GitHubMetrics, type GitHubRecommendation } from './GitHubHotspotMeta';
import './aiHotspots.css';

type Hotspot = {
  id: string;
  source: string;
  title: string;
  summary: string;
  creator_reason: string;
  url: string | null;
  published_at: string | null;
  first_seen_at: string | null;
  github_reading?: boolean;
  chinese_preview?: ChinesePreview | null;
  github_metrics?: GitHubMetrics;
  github_recommendation?: GitHubRecommendation | null;
};

type Feed = {
  dates: string[];
  date: string | null;
  latest_date: string | null;
  latest_scan: { at: string; failed_sources: string[] } | null;
  status: string;
  outdated: boolean;
  fallback_date: string | null;
  digest: {
    window_end: string;
    latest_scan_at: string | null;
    source_counts: Record<string, number>;
    failed_sources: string[];
    aihot_subqueries_failed: string[];
    items: Hotspot[];
  } | null;
};

const sources: Record<string, string> = {
  aihot: 'AI HOT',
  github: 'GitHub',
  'rss-huggingface': 'Hugging Face Blog',
  'rss-github-ai': 'GitHub Blog · AI & ML',
  'rss-simon-willison': 'Simon Willison',
  'rss-latent-space': 'Latent Space',
};

const states: Record<string, string> = {
  partial: '部分信源异常',
  unavailable: '本轮信源全部不可用',
  stale: '生成日报时采集数据已过期',
  damaged: '这份日报暂时无法读取',
  missing: '这一天没有日报',
  not_run: '还没有生成日报',
};

type GitHubSort = 'recommendation' | 'week' | 'total';

function orderGitHub(items: Hotspot[], sort: GitHubSort) {
  const rank = (item: Hotspot) => item.github_recommendation?.rank ?? Infinity;
  const score = (item: Hotspot) => sort === 'week'
    ? item.github_metrics?.stars_week ?? -1
    : item.github_metrics?.stars_total ?? -1;
  return [...items].sort((a, b) => {
    const byRecommendation = rank(a) === rank(b) ? 0 : rank(a) - rank(b);
    return sort === 'recommendation' ? byRecommendation : score(b) - score(a) || byRecommendation;
  });
}

export default function AIHotspots({ refresh }: { refresh: number }) {
  const [date, setDate] = useState('');
  const [feed, setFeed] = useState<Feed | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [sort, setSort] = useState<GitHubSort>('recommendation');
  const [selected, setSelected] = useState<{ day: string; item: Hotspot } | null>(null);
  const restoreFocus = useRef<string | null>(null);

  useEffect(() => {
    let active = true;
    setError('');
    api<Feed>('/ai-hotspots' + (date ? '?date=' + encodeURIComponent(date) : ''))
      .then(data => { if (active) setFeed(data); })
      .catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [date, refresh, retry]);

  useEffect(() => {
    if (!selected && restoreFocus.current) {
      const opener = document.getElementById(restoreFocus.current);
      opener?.focus({ preventScroll: true });
      opener?.scrollIntoView({ block: 'nearest' });
      restoreFocus.current = null;
    }
  }, [selected]);

  const report = feed?.digest;
  const selectedDay = feed?.date;
  const github = orderGitHub(report?.items.filter(item => item.github_reading) ?? [], sort);
  const otherTopics = report?.items.filter(item => !item.github_reading) ?? [];
  const index = feed?.dates.indexOf(feed.date ?? '') ?? -1;
  const older = index >= 0 ? feed?.dates[index + 1] : undefined;
  const newer = index > 0 ? feed?.dates[index - 1] : undefined;
  const hasSourceDetails = Boolean(report && Object.keys(report.source_counts).length);
  const failureText = report?.failed_sources.map(source => sources[source] ?? source).join('、');
  const latestScan = feed?.latest_scan;
  const newerScan = latestScan && (!report?.latest_scan_at ||
    new Date(latestScan.at).getTime() > new Date(report.latest_scan_at).getTime());

  if (selected) {
    const { day, item } = selected;
    return <GitHubHotspotReader key={day + item.id} day={day} identity={item.id}
      title={item.title} url={item.url} initial={item.chinese_preview ?? null}
      metrics={item.github_metrics} recommendation={item.github_recommendation}
      onBack={() => { setSelected(null); setRetry(n => n + 1); }}/>;
  }

  return <section className="ai-hotspots">
    <header className="page-heading">
      <div>
        <h1>每日 AI 热点</h1>
        <p>最近 24 小时的 AI 工具、教程与工作流精选</p>
      </div>
    </header>

    {feed && <div className="ai-hotspot-report">
      <div className="ai-hotspot-report-top">
        <div className="ai-hotspot-date">
          <label htmlFor="ai-hotspot-date"><CalendarDays size={16}/> 日报日期</label>
          <select id="ai-hotspot-date" value={feed.date ?? ''} disabled={!feed.dates.length}
            onChange={event => setDate(event.target.value === feed.latest_date ? '' : event.target.value)}>
            {!feed.date && <option value="">暂无日报</option>}
            {feed.dates.map(day => <option key={day} value={day}>{day}</option>)}
          </select>
          <button className="button" type="button" aria-label="上一份日报" title="上一份日报"
            disabled={!older} onClick={() => older && setDate(older)}><ArrowLeft size={16}/></button>
          <button className="button" type="button" aria-label="下一份日报" title="下一份日报"
            disabled={!newer} onClick={() => newer && setDate(newer === feed.latest_date ? '' : newer)}><ArrowRight size={16}/></button>
        </div>
        {report && <span className="ai-hotspot-count">{report.items.length} 条精选</span>}
      </div>
      {(report || newerScan) && <div className="ai-hotspot-times">
        {report && <span>日报生成 {fmtFullDate(report.window_end)}</span>}
        {report?.latest_scan_at && <span>{newerScan ? '日报采集' : '采集时间'} {fmtFullDate(report.latest_scan_at)}</span>}
        {newerScan && <span>最近采集 {fmtFullDate(latestScan.at)}
          {latestScan.failed_sources.length > 0 && ' · 异常 ' + latestScan.failed_sources.map(source => sources[source] ?? source).join('、')}
        </span>}
        <span>北京时间</span>
      </div>}
      {(states[feed.status] || feed.outdated) && <div className="ai-hotspot-state" role="status">
        <span>{[states[feed.status], failureText, feed.outdated && '最新日报已过期'].filter(Boolean).join(' · ')}</span>
        {feed.fallback_date && <button type="button" className="button"
          onClick={() => setDate(feed.fallback_date ?? '')}><ArrowDownLeft size={15}/> 查看最近可用日报</button>}
      </div>}
      {report && hasSourceDetails && <details className="ai-hotspot-sources">
        <summary>本轮信源</summary>
        <ul>{Object.entries(report.source_counts).map(([id, count]) =>
          <li key={id}><span>{sources[id] ?? id}</span>
            <span>{report.failed_sources.includes(id) ? '采集失败' : count + ' 条候选'}</span></li>
        )}</ul>
        {report.aihot_subqueries_failed.length > 0 && <p>AI HOT 查询异常（{report.aihot_subqueries_failed.join('、')}）</p>}
      </details>}
    </div>}

    {error && <div className="ai-hotspot-state" role="alert">
      <span>{error}</span><button type="button" className="button" onClick={() => setRetry(n => n + 1)}>重试</button>
    </div>}
    {!feed && !error && <p role="status">正在读取日报…</p>}
    {report?.items.length === 0 && (feed?.status === 'ok' || feed?.status === 'partial') &&
      <p className="ai-hotspot-empty">这 24 小时内没有达到精选标准的条目。</p>}

    {github.length > 0 && <section aria-labelledby="github-hotspots-heading">
      <div className="github-hotspots-heading">
        <h2 id="github-hotspots-heading">GitHub 选题</h2>
        <label htmlFor="github-hotspots-sort">排序
          <select id="github-hotspots-sort" value={sort} onChange={event => setSort(event.target.value as GitHubSort)}>
            <option value="recommendation">推荐优先级</option>
            <option value="week">近 7 日新增 Star</option>
            <option value="total">总 Star</option>
          </select>
        </label>
      </div>
      <ul className="ai-hotspot-list">
      {github.map(item => <li key={item.id}>
        <article>
          <p className="ai-hotspot-meta">
            <span>GitHub</span>
            {item.github_metrics?.skill && <SkillBadge/>}
          </p>
          {selectedDay && <h2><button className="ai-hotspot-title-button" type="button" id={'github-hotspot-' + item.id}
              onClick={event => {
                restoreFocus.current = event.currentTarget.id;
                setSelected({ day: selectedDay, item });
              }}>
              <span>{item.title}</span>
              <span className="ai-hotspot-read-action">阅读中文 <ArrowRight size={16}/></span>
            </button></h2>}
            {item.github_metrics && <GitHubStats metrics={item.github_metrics}/>}
            {item.github_recommendation && <GitHubPitch recommendation={item.github_recommendation}/>}
            {(item.chinese_preview?.summary || item.summary) &&
              <p className="ai-hotspot-summary ai-hotspot-card-summary">{item.chinese_preview?.summary || item.summary}</p>}
            {!item.github_recommendation && (item.chinese_preview?.reason || item.creator_reason) &&
              <p className="ai-hotspot-github-reason"><strong>推荐原因</strong>
                {item.chinese_preview?.reason || item.creator_reason}
              </p>}
        </article>
      </li>)}
      </ul>
    </section>}
    {otherTopics.length > 0 && <section aria-label="其他 AI 热点">
      {github.length > 0 && <h2 className="github-hotspots-other-heading">其他 AI 热点</h2>}
      <ul className="ai-hotspot-list">{otherTopics.map(item => <li key={item.id}>
        <article>
          <p className="ai-hotspot-meta">
            <span>{sources[item.source] ?? item.source}</span>
            <span>{item.published_at ? '发布' : '首次发现'} {fmtFullDate(item.published_at ?? item.first_seen_at)}</span>
          </p>
            <h2>{item.title}</h2>
            {item.summary && <p className="ai-hotspot-summary">{item.summary}</p>}
            {item.creator_reason && <p className="ai-hotspot-reason"><strong>选题方向</strong><span>{item.creator_reason}</span></p>}
            {item.url && <a className="ai-hotspot-link" href={item.url} target="_blank" rel="noopener noreferrer">查看原文 <ArrowUpRight size={15}/></a>}
        </article>
      </li>)}</ul>
    </section>}
  </section>;
}
