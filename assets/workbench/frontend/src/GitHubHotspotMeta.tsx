import { Star } from 'lucide-react';
import { fmtFullDate } from './api';

export type GitHubMetrics = {
  skill: boolean;
  created_at: string | null;
  release_at: string | null;
  release_tag: string | null;
  stars_total: number | null;
  stars_week: number | null;
  stars_previous_week: number | null;
  week_source: 'history' | 'trending' | null;
  sampled_at: string | null;
};

export type GitHubRecommendation = {
  rank: number;
  stars: number;
  format: string;
  angle: string;
  reason: string;
};

const counts = new Intl.NumberFormat('zh-CN');
const signed = (value: number) => value > 0 ? '+' + counts.format(value) : counts.format(value);

export function SkillBadge() {
  return <span className="github-skill-badge">Skill 相关</span>;
}

export function GitHubStats({ metrics }: { metrics: GitHubMetrics }) {
  const published = metrics.release_at ?? metrics.created_at;
  const difference = metrics.stars_week != null && metrics.stars_previous_week != null
    ? metrics.stars_week - metrics.stars_previous_week : null;
  const sampleTime = metrics.sampled_at ? ' · 采样 ' + fmtFullDate(metrics.sampled_at) + '（北京时间）' : '';
  const weekTitle = metrics.week_source === 'trending'
    ? 'GitHub Weekly Trending 榜单数据' + sampleTime
    : 'GitHub Star 历史，含今日和此前 6 个统计日' + sampleTime;
  return <div className="github-stats">
    <span className="github-stat-publication" title={metrics.skill && !metrics.release_at ? '暂无可确认的 GitHub Release 发布时间' : undefined}>
      <span>{metrics.release_at ? '首次 Release' : metrics.created_at ? '建库时间' : '发布时间'}</span>
      {published ? <time dateTime={published}>{fmtFullDate(published)}</time> : <strong>待核实</strong>}
      {metrics.release_tag && <span className="github-release-tag">{metrics.release_tag}</span>}
    </span>
    <span className="github-stat-week" title={weekTitle}>
      <span>{metrics.week_source === 'trending' ? '周榜新增 Star' : '近 7 日新增 Star'}</span>
      <strong>{metrics.stars_week == null ? '暂无数据' : signed(metrics.stars_week)}</strong>
      {difference != null && <small>较前 7 日 {signed(difference)}</small>}
    </span>
    <span className="github-stat-total" title={'GitHub 仓库累计 Star' + sampleTime}>
      <span>总 Star</span><strong>{metrics.stars_total == null ? '暂无数据' : counts.format(metrics.stars_total)}</strong>
    </span>
  </div>;
}

export function GitHubPitch({ recommendation }: { recommendation: GitHubRecommendation }) {
  return <div className="github-pitch">
    <div className="github-pitch-rating">
      <strong className="github-priority">选题第 {recommendation.rank} 名</strong>
      <span className="github-editorial-stars" aria-label={'选题推荐 ' + recommendation.stars + ' 星，满分 5 星'}>
        <Star size={14} fill="currentColor" aria-hidden="true"/>
        推荐 {recommendation.stars}/5
      </span>
      <span className="github-pitch-format">{recommendation.format}</span>
    </div>
    <p className="github-pitch-angle">{recommendation.angle}</p>
    <p className="github-pitch-reason">{recommendation.reason}</p>
  </div>;
}

