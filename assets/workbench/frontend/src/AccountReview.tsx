import { useEffect, useState, type ChangeEvent } from "react";
import { ArrowDown, ArrowDownRight, ArrowUp, ArrowUpRight, BarChart3, CalendarDays, ChevronDown, Download, Film,
  LineChart, Play, Timer, TrendingUp, Upload, Users } from "lucide-react";
import AccountTrend, { measures, shortDate, type Day, type Metric } from "./AccountTrend";
import { api, fmtFullDate } from "./api";
import "./accountReview.css";

type Count = number | null | undefined;
type Work = {
  id: string; title: string; category: string; manual: boolean; published_at: string;
  visibility: string; form: string; views?: number; completion?: number; five_seconds?: number;
  two_second_exit?: number; fans?: number; likes?: number; favorites?: number;
};
type Group = { category: string; count: number; samples: number; median_views: Count; median_completion: Count; completion_samples: number };
type Summary = {
  followers: Count; opening_followers: Count; net: Count; growth: Count; net_recent: Count; net_prior: Count; net_week_change: Count;
  views: Count; views_recent: Count; views_prior: Count; views_week_change: Count; published: Count; coverage: Record<string, number>;
  peak: Day | null; completion: Count; detail_completion: Count; completion_samples: number; gained: Count; lost: Count;
  top_work: Work | null; groups: Group[];
};
type Platform = { id: string; label: string; updated_at?: string; series: Day[]; works: Work[]; summary: Summary };
type Report = { start: string; end: string; default_end: string; platforms: Platform[]; categories: string[] };
const platforms = [
  { id: "douyin", label: "抖音", url: "https://creator.douyin.com/" },
  { id: "xiaohongshu", label: "小红书", url: "https://creator.xiaohongshu.com/" },
  { id: "bilibili", label: "B站", url: "https://member.bilibili.com/" },
  { id: "wechat", label: "视频号", url: "https://channels.weixin.qq.com/" },
];
const count = (value: Count) => value == null ? "—" : value.toLocaleString("zh-CN");
const signed = (value: Count) => value == null ? "—" : (value > 0 ? "+" : "") + count(value);
const percent = (value: Count) => value == null ? "—" : (value * 100).toFixed(2) + "%";
const delta = (value: Count) => value == null ? "—" : (value > 0 ? "+" : "") + percent(value);
const title = (text: string) => text.split(/\r?\n/)[0];
const tone = (n: Count) => n == null || n === 0 ? "" : n > 0 ? "positive" : "negative";

function Change({ value }: { value: Count }) {
  return <span className={`account-change ${tone(value)}`}>{value != null && value !== 0 &&
    (value > 0 ? <ArrowUpRight size={14} aria-hidden="true"/> : <ArrowDownRight size={14} aria-hidden="true"/>)}{delta(value)}</span>;
}

const workMetrics = [
  { key: "views", label: "播放量", format: count },
  { key: "completion", label: "完播率", format: percent },
  { key: "five_seconds", label: "5 秒留存率", format: percent },
  { key: "two_second_exit", label: "2 秒跳出率", format: percent },
  { key: "fans", label: "涨粉", format: signed },
] as const;

type WorkMetric = typeof workMetrics[number];
type WorkSort = "published_at" | WorkMetric["key"];
type RankedWork = { work: Work; rank?: number };

function orderWorks(works: Work[], sort: WorkSort): RankedWork[] {
  const recent = (a: Work, b: Work) => b.published_at.localeCompare(a.published_at) || a.id.localeCompare(b.id);
  const chronological = [...works].sort(recent);
  if (sort === "published_at") return chronological.map(work => ({ work }));

  const measured = chronological.filter(work => work[sort] != null);
  const direction = sort === "two_second_exit" ? 1 : -1;
  measured.sort((a, b) => direction * (a[sort]! - b[sort]!) || recent(a, b));
  let rank = 0;
  let previous: Count;
  const ranked = measured.map((work, index) => {
    if (work[sort] !== previous) rank = index + 1;
    previous = work[sort];
    return { work, rank };
  });
  return [...ranked, ...chronological.filter(work => work[sort] == null).map(work => ({ work }))];
}

function WorkList({ works, sort, onSort, topWork, categories, pending, onCategory }: {
  works: RankedWork[]; sort: WorkSort; onSort: (sort: WorkSort) => void; topWork?: string;
  categories: string[]; pending: string; onCategory: (work: Work, category: string) => void;
}) {
  if (!works.length) return <div className="account-chart-empty">当前筛选下暂无作品明细</div>;
  const ranking = workMetrics.find(metric => metric.key === sort);

  return <div className="account-works-container">
    <div className="account-works-heading">
      <span>作品 / 发布时间</span>
      {workMetrics.map(metric => <button key={metric.key} type="button"
        aria-label={`按${metric.label}排序`} aria-pressed={metric.key === sort}
        title={metric.key === "two_second_exit" ? "从低到高" : "从高到低"}
        onClick={() => onSort(metric.key)}>
        {metric.label}
        {metric.key === sort && (sort === "two_second_exit"
          ? <ArrowUp size={12} aria-hidden="true"/> : <ArrowDown size={12} aria-hidden="true"/>)}
      </button>)}
    </div>
    <ul className="account-works-list" aria-label={ranking ? `${ranking.label}排名` : "按发布时间排列的作品"}>
      {works.map(({ work, rank }) => <li key={work.id} className={`account-work-card${work.id === topWork ? " is-top" : ""}`}>
        <div className="account-work-info">
          <h3 title={title(work.title)}>{title(work.title)}</h3>
          <p className="account-work-meta">
            <time dateTime={work.published_at}><CalendarDays size={14} aria-hidden="true"/>{fmtFullDate(work.published_at)}</time>
            {work.form && <span>{work.form}</span>}
            {work.visibility && <span>{work.visibility}</span>}
          </p>
          <div className="account-work-tags">
            <label className="account-category-field" data-category={work.category}>
              <select aria-label={`修改作品类型 ${title(work.title).slice(0, 20)}`} disabled={Boolean(pending)} value={work.category}
                title={work.manual ? "已确认分类" : "标题初判，可手动修改"} onChange={event => onCategory(work, event.target.value)}>
                {categories.map(category => <option key={category}>{category}</option>)}
              </select>
              <ChevronDown size={13} aria-hidden="true"/>
            </label>
            {rank != null ? <span className="account-top-work">第 {rank} 名</span> : !ranking && work.id === topWork &&
              <span className="account-top-work"><TrendingUp size={13}/> 播放最高</span>}
          </div>
        </div>
        <dl className="account-work-metrics">
          {workMetrics.map(metric => <div key={metric.key} className={metric.key === sort ? "current-metric" : undefined}>
            <dt>{metric.label}</dt><dd>{metric.format(work[metric.key])}</dd>
          </div>)}
        </dl>
        <details className="account-work-caption">
          <summary>作品原文 <ChevronDown size={14} aria-hidden="true"/></summary>
          <p>{work.title}</p>
        </details>
      </li>)}
    </ul>
  </div>;
}

function Review({ platform }: { platform: Platform }) {
  const s = platform.summary;
  const share = s.views && s.peak?.views != null ? s.peak.views / s.views : null;
  const groups = s.groups.filter(group => group.samples >= 2).sort((a, b) => (b.median_views ?? 0) - (a.median_views ?? 0));
  const first = groups[0];
  const lowestCompletion = platform.works.filter(w => (!w.visibility || w.visibility === "公开") && w.completion != null && (w.views ?? 0) > 0)
    .sort((a, b) => a.completion! - b.completion!)[0];
  return <section className="account-panel account-review">
    <h2>账号复盘</h2>
    <div className="account-findings">
      {s.net_recent != null && s.net_prior != null && <div><h3>涨粉节奏</h3>
        <p>最近 7 天净增 <strong>{count(s.net_recent)}</strong>，前 7 天为 {count(s.net_prior)}，周变化 {delta(s.net_week_change)}。</p></div>}
      {s.peak && s.peak.views != null && <div><h3>播放波动</h3>
        <p>{shortDate(s.peak.day)} 播放峰值 <strong>{count(s.peak.views)}</strong>{share != null && `，占区间播放的 ${percent(share)}`}。
          {s.views_week_change != null && `最近 7 天较前 7 天 ${delta(s.views_week_change)}。`}</p></div>}
      {s.top_work && <div><h3>内容方向</h3><p>区间发布作品中，「{title(s.top_work.title).slice(0, 55)}」累计播放最高（{count(s.top_work.views)}）。{first && `${first.category}有 ${first.samples} 条公开播放样本，单条播放中位数 ${count(first.median_views)}。可复拍表现较好的题材，验证能否复现。`}</p></div>}
      {lowestCompletion && <div><h3>留存观察</h3><p>「{title(lowestCompletion.title).slice(0, 50)}」完播率 <strong>{percent(lowestCompletion.completion)}</strong>，为当前公开样本中最低。可对照它的时长、开场与步骤展开速度。</p></div>}
      {s.net_recent == null && !s.peak && !s.top_work && !lowestCompletion && <p>导入平台日数据和作品明细后生成复盘。</p>}
    </div>
  </section>;
}

function downloadHeader(file: string, columns: string) {
  const url = URL.createObjectURL(new Blob(["\uFEFF", columns, "\r\n"], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = file;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function AccountReview() {
  const [report, setReport] = useState<Report>();
  const [end, setEnd] = useState("");
  const [selected, setSelected] = useState("douyin");
  const [metric, setMetric] = useState<Metric>("views");
  const [focusDay, setFocusDay] = useState<{ period: string; index: number }>();
  const [sort, setSort] = useState<WorkSort>("published_at");
  const [filter, setFilter] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let live = true;
    api<Report>("/account-review" + (end ? "?end=" + encodeURIComponent(end) : ""))
      .then(value => { if (live) setReport(value); })
      .catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [end, revision]);

  const platform = report?.platforms.find(row => row.id === selected);
  const data = platform?.summary;
  const period = report?.end ?? "";
  const activeDay = focusDay?.period === period ? focusDay.index : 29;
  const selectDay = (index: number) => setFocusDay({ period, index });
  const comparableViews = (report?.platforms ?? []).filter(row => row.summary.views != null);
  const maxPlatformViews = Math.max(1, ...comparableViews.map(row => row.summary.views ?? 0));
  const works = orderWorks((platform?.works ?? []).filter(work => !filter || work.category === filter), sort);
  async function upload(event: ChangeEvent<HTMLInputElement>) {
    const files = [...(event.target.files ?? [])];
    event.target.value = "";
    if (!files.length) return;
    setBusy(true);
    setError("");
    setNotice("");
    const success: string[] = [], failures: string[] = [];
    try {
      for (const file of files) {
        try {
          const result = await api<{ days: number; works: number }>("/account-review/" + selected + "/import", "POST", file);
          success.push(`${file.name}（${result.days} 天、${result.works} 条作品）`);
        } catch (e) {
          failures.push(file.name + " · " + (e as Error).message);
        }
      }
      if (success.length) {
        setNotice("已导入 " + success.join("、"));
        setRevision(n => n + 1);
      }
      if (failures.length) setError(failures.join("；"));
    } finally { setBusy(false); }
  }

  async function categorize(work: Work, category: string) {
    setPending(work.id);
    setError("");
    try {
      await api(`/account-review/${selected}/works/${work.id}`, "PATCH", { category });
      setRevision(n => n + 1);
    } catch (e) { setError((e as Error).message); }
    finally { setPending(""); }
  }

  return <div className="account-page">
    <header className="page-heading account-heading">
      <div>
        <h1>账号数据复盘</h1>
        <p>{report ? `${report.start} 至 ${report.end} · 30 天 · 北京时间` : "30 天 · 北京时间"}</p>
      </div>
      <label className="account-date"><CalendarDays size={16} /> 截止日期 <input type="date" aria-label="截止日期" value={end || report?.default_end || ""} onChange={e => setEnd(e.target.value)} /></label>
    </header>

    <div className="account-toolbar">
      <div className="account-tabs" role="group" aria-label="选择平台">{platforms.map(item =>
        <button key={item.id} type="button" className="button" aria-pressed={selected === item.id} disabled={busy || Boolean(pending)}
          onClick={() => {setSelected(item.id);setFilter("");setNotice("");setError("");}}>
          {item.label}{report?.platforms.find(v => v.id === item.id)?.updated_at ? "" : " · 待导入"}
        </button>
      )}</div>
      <label className="button primary account-upload"><Upload size={16}/>{busy ? "导入中…" : "导入平台数据"}
        <input type="file" aria-label="导入平台数据" accept=".xlsx,.csv" multiple disabled={busy} onChange={upload}/>
      </label>
    </div>
    {error && <p role="alert" className="account-error">{error}</p>}
    {notice && <p role="status" className="account-note">{notice}</p>}
    {!report && !error && <p className="account-note">正在读取账号数据…</p>}
    {report && platform && data && <>
      {!platform.updated_at && <section className="account-panel account-empty">
        <BarChart3 size={28}/><h2>{platform.label}暂无可用数据</h2>
        <p>导入创作者后台的日数据和作品明细，即可加入同时间段对比。</p>
        <a className="button" href={platforms.find(p => p.id === selected)?.url} target="_blank" rel="noreferrer">打开创作者后台</a>
      </section>}
      {platform.updated_at && <>
        <div className="account-kpis" aria-label="账号核心指标">
          <div className="account-kpi-lead"><div><span>期末粉丝</span><Users size={17}/></div><strong>{count(data.followers)}</strong><small>期初 {count(data.opening_followers)}</small></div>
          <div><div><span>30 天粉丝净增</span><TrendingUp size={17}/></div><strong>{signed(data.net)}</strong><small>净增比例 <Change value={data.growth}/></small></div>
          <div><div><span>近 7 天涨粉增速</span><LineChart size={17}/></div><strong className={tone(data.net_week_change)}>{delta(data.net_week_change)}</strong><small>{count(data.net_recent)} 对比前 7 天 {count(data.net_prior)}</small></div>
          <div><div><span>30 天总播放</span><Play size={17}/></div><strong>{count(data.views)}</strong><small>近 7 天环比 <Change value={data.views_week_change}/></small></div>
          <div><div><span>30 天投稿量</span><Film size={17}/></div><strong>{count(data.published)}</strong><small>明细 {platform.works.length} 条 · 公开 {platform.works.filter(work => work.visibility === "公开").length} 条</small></div>
          <div><div><span>{data.completion != null ? "账号完播率" : "作品样本完播率"}</span><Timer size={17}/></div><strong>{percent(data.completion ?? data.detail_completion)}</strong>
            <small>{data.completion != null ? "按区间播放量加权" : data.completion_samples ? `${data.completion_samples} 条公开作品 · 播放加权` : "等待完整完播数据"}</small>
          </div>
        </div>

        <div className="account-plots">
          <section className="account-panel account-chart-panel">
            <div className="account-section-title"><div><h2>粉丝总量</h2>
              <p className="account-sub">吸粉 {count(data.gained)} · 脱粉 {count(data.lost)}</p></div><LineChart size={20} aria-hidden="true"/>
            </div>
            <AccountTrend days={platform.series} metric="followers" active={activeDay} onDay={selectDay}/>
          </section>
          <section className="account-panel account-chart-panel">
            <div className="account-section-title"><div><h2>{measures[metric]}</h2>
              {metric === "views" && data.peak && <button type="button" className="account-peak" onClick={() => {
                const index = platform.series.findIndex(day => day.day === data.peak?.day);
                if (index >= 0) selectDay(index);
              }}>峰值 {shortDate(data.peak.day)} · {count(data.peak.views)} 次</button>}
              {metric !== "views" && <p className="account-sub">有效数据 {data.coverage[metric]} / 30 天</p>}</div>
              <select aria-label="趋势指标" value={metric} onChange={event => setMetric(event.target.value as Metric)}>
                {Object.entries(measures).filter(([value]) => value !== "followers").map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </div>
            <AccountTrend days={platform.series} metric={metric} active={activeDay} onDay={selectDay}
              peakDay={metric === "views" ? data.peak?.day : undefined}/>
          </section>
        </div>

        <section className="account-panel account-performance" aria-labelledby="account-work-title">
          <div className="account-section-title account-performance-title">
            <div>
              <h2 id="account-work-title">作品表现</h2>
              <p className="account-sub">{works.length} / {platform.works.length} 条作品 · 导出时累计值 · 北京时间</p>
            </div>
            <div className="account-work-controls">
              <label>类型 <select aria-label="筛选作品类型" value={filter} onChange={event => setFilter(event.target.value)}>
                <option value="">全部类型</option>{report.categories.map(category => <option key={category}>{category}</option>)}
              </select></label>
              <label>排序 <select aria-label="作品排序" value={sort} onChange={event => setSort(event.target.value as WorkSort)}>
                <option value="published_at">最近发布</option>
                {workMetrics.map(metric => <option key={metric.key} value={metric.key}>
                  {metric.label}{metric.key === "two_second_exit" ? "（低到高）" : ""}
                </option>)}
              </select></label>
              <button type="button" className="button account-exit-sort" aria-pressed={sort === "two_second_exit"}
                aria-label="按2 秒跳出率排序" title="从低到高" onClick={() => setSort("two_second_exit")}>
                2 秒跳出率 <ArrowUp size={13} aria-hidden="true"/>
              </button>
            </div>
          </div>
          <WorkList works={works} sort={sort} onSort={setSort} topWork={data.top_work?.id} categories={report.categories}
            pending={pending} onCategory={categorize}/>
          {data.groups.length > 0 && <details className="account-type-summary">
            <summary>内容类型统计 <ChevronDown size={16} aria-hidden="true"/></summary>
            <div className="account-type-list">{data.groups.map(group =>
              <div key={group.category}><strong>{group.category}</strong><span>{group.count} 条 · 公开播放样本 {group.samples} 条</span>
                <small>播放中位数 {count(group.median_views)} · 完播中位数 {percent(group.median_completion)}（{group.completion_samples} 条）</small></div>
            )}</div>
          </details>}
        </section>

        <Review platform={platform}/>
        <details className="account-panel account-daily"><summary>查看逐日数据 · 30 天</summary>
          <div className="account-table-wrap"><table><thead><tr><th>日期</th><th>总粉丝</th><th>净增</th><th>播放</th><th>投稿</th><th>完播</th><th>5 秒留存</th><th>2 秒跳出</th></tr></thead>
            <tbody>{[...platform.series].reverse().map(day => <tr key={day.day}>
              <td>{day.day}</td><td>{count(day.followers)}</td><td>{signed(day.net)}</td><td>{count(day.views)}</td>
              <td>{count(day.published)}</td><td>{percent(day.completion)}</td><td>{percent(day.five_seconds)}</td><td>{percent(day.two_second_exit)}</td>
            </tr>)}</tbody></table></div>
        </details>
      </>}
      <section className="account-panel">
        <h2>平台对比</h2>
        <p className="account-sub">同一组日期。平台以各自后台的播放口径统计。区间总量显示完整 30 天的数据。</p>
        <div className="account-table-wrap"><table>
          <thead><tr><th>平台</th><th>期末粉丝</th><th>粉丝净增</th><th>净增比例</th><th>30 天播放</th><th>投稿量</th><th>播放数据覆盖</th></tr></thead>
          <tbody>{report.platforms.map(row => {
            const s = row.summary;
            return <tr key={row.id}><th>{row.label}</th><td>{count(s.followers)}</td><td>{signed(s.net)}</td>
              <td>{delta(s.growth)}</td><td>
                {count(s.views)}{comparableViews.length > 1 && s.views != null && <span className="account-comparison-meter" aria-hidden="true">
                  <i style={{width: `${s.views / maxPlatformViews * 100}%`}}/>
                </span>}
              </td><td>{count(s.published)}</td><td>{row.updated_at ? `${s.coverage.views}/30 天` : "待导入"}</td></tr>;
          })}</tbody>
        </table></div>
      </section>
      <details className="account-panel account-daily">
        <summary>数据来源、指标口径与导入模板</summary>
        <p>支持抖音创作者后台「数据中心」的投稿和粉丝 XLSX，以及「内容管理」的作品列表 XLSX。其他平台可按下方字段导入 XLSX 或 CSV。空字段显示「—」。</p>
        <p>净增比例用 30 天净增除以期初粉丝。7 天增速用最近 7 天和前 7 天的净增比较。公开作品样本完播率按各作品累计播放量加权，和账号区间完播率分列。作品明细里的 5 秒留存对应导出字段「5秒完播率」。投稿量来自逐日报表，作品明细以导出时存在的作品和可见状态为准，日期分布可能有差异。</p>
        {platform.updated_at && <p>最近导入 {fmtFullDate(platform.updated_at)}。</p>}
        <div className="account-work-controls">
          <button type="button" className="button" onClick={() => downloadHeader("账号逐日模板.csv", "日期,总粉丝量,粉丝净增,吸粉量,脱粉量,总播放量,投稿量,完播率,5秒完播率,2秒跳出率")}><Download size={15}/>逐日模板</button>
          <button type="button" className="button" onClick={() => downloadHeader("作品明细模板.csv", "作品名称,发布时间,体裁,审核状态,播放量,完播率,5秒完播率,2秒跳出率,粉丝增量,点赞量,收藏量")}><Download size={15}/>作品模板</button>
        </div>
      </details>
    </>}
  </div>;
}
