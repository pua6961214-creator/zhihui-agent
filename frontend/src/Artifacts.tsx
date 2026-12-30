import { useEffect, useState, type ReactNode } from "react";
import {
  ArrowDownToLine,
  ArrowUpRight,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  LoaderCircle,
  Maximize2,
  PencilLine,
  X,
  ChevronDown,
  BookHeart,
  Images,
} from "lucide-react";
import {
  archiveURL,
  roleNames,
  cutoutURL,
  file,
  styles,
  unfinished,
  type Job,
  type Stage,
  type Result,
  type Turn,
} from "./api";
import { Dialog, Editor } from "./Dialog";
import { ToolActivity } from "./ToolActivity";
import { WorkFeedback } from "./DesignMemory";
import { ReferenceReport } from "./ReferenceReport";

export type Preview = { result: Result; index: number };
const themes = {
  sunlit: "日光影棚",
  prism: "冷光折射",
  botanical: "花叶插画",
  silk: "柔光丝缎",
  linen: "自然窗光",
  comic: "撞色漫画",
};
const patterns = {
  arch: "拱廊",
  rays: "放射",
  folds: "折面",
  orbit: "环线",
  lattice: "窗影",
  ripple: "涟漪",
  wave: "波浪",
  terrace: "阶梯",
};
const surfaces = {
  paper: "纸面",
  stone: "石台",
  oak: "木纹",
  glass: "玻璃",
  satin: "缎面",
};
const palettes = {
  amber: "琥珀",
  jade: "青翠",
  lagoon: "湖蓝",
  rose: "柔粉",
  cobalt: "冰蓝",
  oat: "米白",
  citrus: "黄青",
};
function stageName(frame: { stage?: Stage | null; setting: keyof typeof themes }) {
  return frame.stage
    ? palettes[frame.stage.palette] + patterns[frame.stage.pattern]
    : themes[frame.setting];
}
function CreativeReport({ job }: { job: Result }) {
  const { creative, materials, execution, checks, production } = job.plan;
  const board = production?.director;
  const strategy = job.plan.marketing;
  const editorial = strategy?.editorial;
  const selling = strategy?.selling;
  const research = strategy?.research;
  const usedReviews = selling?.voices.some((v) => "回应顾虑" in v.scores);
  if (!creative) return null;
  const method = {
    vision: creative.story.recovered_roles?.length ? "多模态策划 · 设计库补齐" : "多模态策划",
    local: "本地策划",
    fallback:
      job.plan.references?.art?.source === "vision" ? "视觉参考分析 · 本地分镜" : "本地分镜",
  }[creative.source];
  const family = {
    snack: "零食",
    beauty: "美妆护肤",
    digital: "数码",
    living: "日用家居",
    general: "通用",
  }[creative.story.family];
  const prop =
    (production?.edition ?? 0) >= 9
      ? checks?.scene?.fusion?.props.join("、")
      : { plate: "陶盘", boat: "纸船", plinth: "展台", none: "" }[creative.story.prop];
  return (
    <details className="creative-report">
      <summary>
        {method} · {family}
        {prop ? " · " + prop : ""}
        {materials?.length
          ? " · 附图通过筛选 " + materials.filter((m) => m.accepted).length + "/" + materials.length
          : ""}{" "}
        · 查看选图依据
      </summary>
      {board && (
        <details className="production-log">
          <summary>
            创意总监 · {board.tone} ·{" "}
            {board.options.length ? `比较 ${board.options.length} 套` : "创意简报"}
          </summary>
          <p>
            {board.origin} · {palettes[board.palette]}色板
            {board.color && ` · 实拍主体中约 ${Math.round(board.fraction * 100)}% 为${board.color}`}
          </p>
          {Object.keys(board.evidence).length ? (
            <p>
              {Object.entries(board.evidence)
                .map(([fact, source]) => `${fact}（${source}）`)
                .join("、")}
            </p>
          ) : (
            <p>缺少可核实的本品特征，仅按实拍和使用场景策划。</p>
          )}
          {job.plan.shots.map(
            ({ kind, label }) =>
              board.priorities[kind] && (
                <p key={kind}>
                  <b>{label}</b> · {board.priorities[kind]}
                </p>
              ),
          )}
          <p>
            {board.summary}
            {board.revised && " · 之后有调整，评分仅对应调整前的画面"}
          </p>
          {!!board.options.length && (
            <>
              <small>
                依次为海报、卖点和细节。A 为初版，B
                为另一个成图，白底图共用。综合分仅供同款比较，优势不明显时保留初版。
              </small>
              {board.options.map((option) => (
                <p key={option.name}>
                  <b>
                    {option.name === board.selection ? "入选 · " : ""}
                    {option.name}　{option.score.toFixed(2)}
                  </b>
                  {"　"}
                  {option.layouts.join(" / ")}
                  {option.reasons.length > 0 && <small>未通过 · {option.reasons.join("、")}</small>}
                </p>
              ))}
            </>
          )}
        </details>
      )}
      {editorial && (
        <details className="production-log editorial-review">
          <summary>
            文案策划
            {editorial.combinations
              ? ` · 比较 ${editorial.combinations} 组，保留 ${editorial.combinations - editorial.rejected} 组候选`
              : " · 商品用途待核对"}
          </summary>
          {!editorial.combinations && (
            <p>图片不足以确认商品用途。可以补充商品名称或真实卖点，再让智绘改写。</p>
          )}
          {strategy?.cue && <p>外观线索 · {strategy.cue}，请对照实物核实。</p>}
          <dl>
            {job.plan.shots.map(({ kind, text }) => {
              if (kind === "white" || !text) return null;
              const purpose = { scene: "使用场景", feature: "购买理由", detail: "实物细节" }[kind];
              return (
                <div key={kind}>
                  <dt>{purpose}</dt>
                  <dd>
                    <b>{text.headline}</b>
                    {text.subtitle && "　" + text.subtitle}
                    {editorial.anchors?.[kind] && (
                      <small className="design-sources">本品依据 · {editorial.anchors[kind]}</small>
                    )}
                  </dd>
                </div>
              );
            })}
          </dl>
        </details>
      )}
      {research && (
        <details className="production-log selling-copy">
          <summary>
            商品事实与消费评价 · {research.sources.filter((s) => s.kind === "评价").length} 条评价
          </summary>
          <p>
            {research.binding || "未绑定具体款式"} ·{" "}
            {research.facts.length
              ? "本品资料支持 " + research.facts.join("、")
              : "只采纳本品已核对的线索"}
          </p>
          {usedReviews && (
            <p>
              从「{research.concern}」出发，以「{research.basis}」为依据，回应「{research.motive}
              」。
            </p>
          )}
          {research.note && <p>{research.note}</p>}
          {research.sources.map((h) => (
            <div
              key={h.source_id}
              className={usedReviews && h.topic === research.angle ? "picked" : ""}
            >
              <b>
                {h.scope}
                {h.kind}
                {h.automatic && " · 公开页提取"}
              </b>
              <span>
                {h.kind === "评价" ? h.concern : [...h.terms, ...h.specs].join("、") || "资料核对"}
              </span>
              <small>
                {h.sentiment &&
                  { positive: "正向", negative: "负向", neutral: "中性", mixed: "褒贬并见" }[
                    h.sentiment
                  ] + " · "}
                {h.page.startsWith("https://") && (
                  <a href={h.page} rel="noopener noreferrer" target="_blank">
                    查看来源页
                  </a>
                )}
              </small>
            </div>
          ))}
          <small>
            评价展示的是归纳后的消费关注点。同类商品参数和用户体验不能证明本品具有相同功能。
          </small>
        </details>
      )}
      {selling && (
        <details className="production-log selling-copy">
          <summary>卖点分析与品牌文案{selling.choice && " · " + selling.choice}</summary>
          {selling.primary && (
            <p>
              本品卖点 · {selling.primary}
              {selling.compared > 0 && (
                <small>
                  参考标题中有 {selling.shared} / {selling.compared}{" "}
                  条提及。未提及不代表其他商品不具备。
                </small>
              )}
            </p>
          )}
          {selling.primary && selling.motive && (
            <p>
              购买动机推测 ·{" "}
              {[selling.audience, selling.concern, selling.motive].filter(Boolean).join(" / ")}
            </p>
          )}
          <p>{selling.note}</p>
          {strategy?.draft_checks && Object.keys(strategy.draft_checks).length > 0 && (
            <p>
              视觉稿初筛 ·{" "}
              {Object.entries(strategy.draft_checks)
                .map(([name, n]) => name + " " + n)
                .join(" / ")}
            </p>
          )}
          {selling.reviewer && selling.reviewer !== "未调用" && <p>{selling.reviewer}</p>}
          {Object.keys(selling.preference ?? {}).length > 0 && (
            <p>已按当前品牌与同类商品的文案反馈调整排序。你可以在设计记忆里撤销。</p>
          )}
          {selling.voices.map(({ voice, text, scores }) => (
            <div key={voice} className={voice === selling.choice ? "picked" : ""}>
              <b>
                {voice === selling.choice && "已选 · "}
                {voice}
              </b>
              <span>
                {text.headline}　{text.subtitle}
              </span>
              {selling.edits?.[voice] && <small>{selling.edits[voice]}，已重新核对本品依据</small>}
              <small>
                内部评分 {Object.values(scores).reduce((n, x) => n + x, 0)} ·{" "}
                {Object.entries(scores)
                  .map(([k, v]) => k + " " + v)
                  .join(" / ")}
              </small>
            </div>
          ))}
          {selling.references.length > 0 && <p>同类广告写法参考</p>}
          {selling.references.map(({ id, brand, page, move }) => (
            <small key={id}>
              {page.startsWith("https://") ? (
                <a href={page} target="_blank" rel="noopener noreferrer">
                  {brand}
                </a>
              ) : (
                brand
              )}{" "}
              · {move}
            </small>
          ))}
        </details>
      )}
      {production?.takes?.length ? (
        <details className="production-log">
          <summary>实拍素材 · {production.takes.length} 处已核验</summary>
          <ul className="take-list">
            {production.takes.map((take, index) => {
              const [x, y, r, b] = take.box;
              const roles = job.plan.shots
                .filter((s) => index === 0 || checks?.[s.kind]?.take_ids?.includes(index))
                .map((s) => s.label);
              return (
                <li key={index}>
                  <img
                    src={`/api/jobs/${job.id}/takes/${index}`}
                    alt={take.label}
                    loading="lazy"
                    width={82}
                    height={82}
                  />
                  <b>{take.label}</b>
                  <small>
                    {r - x} × {b - y} px ·{" "}
                    {take.rim
                      ? "可在器皿内露出局部"
                      : take.use === "whole"
                        ? "散装实拍"
                        : take.use === "view"
                          ? "完整视角"
                          : take.use === "pack"
                            ? "保留原貌"
                            : "仅限取景"}
                  </small>
                  <small>{roles.length ? roles.join("、") : "备用"}</small>
                </li>
              );
            })}
          </ul>
        </details>
      ) : null}
      {materials?.map((row) => (
        <p key={row.role}>
          {roleNames[row.role]} · {row.accepted ? "通过筛选" : "未采用"}　
          {row.similarity != null && "整图相似度 " + row.similarity.toFixed(2) + " · "}
          {row.note}
        </p>
      ))}
      {production && (
        <details className="production-log">
          <summary>
            {
              {
                auto: "自动策划",
                studio: "摄影布光优先",
                graphic: "动感海报优先",
                editorial: "细节编排优先",
              }[production.strategy]
            }
            {production.steps.length > 0
              ? " · " + production.steps.length + " 步设计记录"
              : " · 修订版"}
          </summary>
          {production.shoot && (
            <p>
              主海报布光方案 · {production.shoot.focal} mm ·{" "}
              {production.shoot.key === "left" ? "左" : "右"}侧
              {{ window: "窗光", strip: "条形光", diffuse: "柔光" }[production.shoot.modifier]} ·
              台面起点 {production.shoot.horizon}%
            </p>
          )}
          <ol>
            {production.steps.map((s, i) => {
              const label = job.plan.shots.find((shot) => shot.kind === s.role)?.label;
              return (
                <li key={i}>
                  {label && !s.result.startsWith(label) ? label + " · " : ""}
                  {s.result}
                </li>
              );
            })}
          </ol>
          {production.screening && !production.steps.length && <p>{production.screening}</p>}
        </details>
      )}
      {job.plan.shots.map((shot) => {
        const group = creative.options[shot.kind];
        if (!group?.length) return null;
        const top = group[0];
        const spread = top.treatment?.composition;
        const evidence = creative.evidence?.[shot.kind] ?? [];
        const measured = checks?.[shot.kind];
        const fusion = measured?.fusion;
        const table = fusion?.table;
        const candidates = production?.candidates[shot.kind];
        return (
          <div key={shot.kind}>
            <strong>{shot.label}</strong>
            <span>
              {top.photo ? "摄影原景" : top.title || stageName(top)} ·{" "}
              {{ left: "居左", right: "居右", center: "居中" }[top.anchor]}
              {creative.story.recovered_roles?.includes(shot.kind) && " · 设计库补齐"}
              {measured && " · 主体长边 " + Math.round(measured.long_edge * 100) + "%"}
            </span>
            <span>
              选中 {top.score.toFixed(1)}
              {candidates
                ? " / " + candidates.length + " 版入围"
                : group.length > 1
                  ? "　备选 " + group[1].score.toFixed(1)
                  : ""}
            </span>
            {!!candidates?.[0]?.metrics?.caption_px && (
              <small className="design-sources">
                选图时的字高 · 标题 {Math.round(candidates[0].metrics.title_px)} px · 副句{" "}
                {Math.round(candidates[0].metrics.caption_px)} px
              </small>
            )}
            {table && (
              <span>
                {table.material === "glaze" ? "釉陶碗" : "折纸托"}
                {" · "}
                {table.count} 处实拍
                {table.tiers === 2 ? "前后错落" : "沿口摆放"}
                {" · "}
                {fusion?.key === "left" ? "左侧" : "右侧"}
                {{ strip: "条形光", window: "窗光", diffuse: "柔光" }[table.modifier]}
                {table.backlit && "与逆光"}
              </span>
            )}
            {evidence?.length || table ? (
              <details className="design-sources">
                <summary>
                  设计依据 · {evidence.map((ref) => ref.title).join(" / ") || "摆盘与光照"}
                </summary>
                {fusion && (
                  <p>
                    {fusion.key === "left" ? "左侧主光" : "右侧主光"} · 接触投影{" "}
                    {fusion.contact_pixels} px
                    {fusion.props.length > 0 && " · " + fusion.props.join("、")}
                    {(fusion.projection || fusion.surface === "wood") &&
                      " · 俯角 " + fusion.elevation + "°"}
                    {fusion.reflection > 0 &&
                      " · 反射强度上限 " + Math.round(fusion.reflection * 100) + "%"}
                  </p>
                )}
                {candidates?.length && (production?.edition ?? 0) >= 6 ? (
                  <p>
                    {board?.options.length
                      ? "单图排版和审美分用于初筛。最终选择还考虑整套风格、实物一致性与构图变化。"
                      : candidates[0].ad_score != null
                        ? (production?.edition ?? 0) >= 13
                          ? `${production?.ad_judge} · 单图综合分约含排版 49%、电商审美 42%、LAION 9%，整套复核后可能改选。`
                          : `${production?.ad_judge} · 排版 64% + 电商审美 24% + LAION 12%，原始预测值换算后计分。`
                        : candidates[0].aesthetic != null
                          ? `本地审美模型 ${production?.judge} · 排版 78% + 审美 22%，原始预测值换算后计入总分。`
                          : "本组按排版评分选图，未使用审美模型。"}
                  </p>
                ) : null}
                {candidates?.map((c, i) => (
                  <p key={i}>
                    <b>
                      {i === 0 ? "采用" : "备选"} · {c.title}
                      {!board?.options.length && "　" + c.score.toFixed(1)}
                    </b>
                    {c.layout_score != null && (
                      <small>
                        {c.font_name && c.font_name + " · "}排版 {c.layout_score.toFixed(1)}
                        {c.ad_score != null && " · 电商审美 " + c.ad_score.toFixed(2) + "/5"}
                        {c.aesthetic != null && " · 审美原始值 " + c.aesthetic.toFixed(2)}
                      </small>
                    )}
                    <small>
                      标题层次 {Math.round(c.metrics.hierarchy * 100)} · 文字区清晰度{" "}
                      {Math.round(c.metrics.quiet * 100)} · 主体突出度{" "}
                      {Math.round(c.metrics.prominence * 100)}
                    </small>
                  </p>
                ))}
                {production?.rejected[shot.kind] ? (
                  <p>排除 {production.rejected[shot.kind]} 版未通过实物或文字检查的构图。</p>
                ) : null}
                {top.photo && <p>采用通过文字、实物与视觉复核的模型原景，商品来自上传底图。</p>}
                {spread?.flow && (
                  <p>
                    {top.title}
                    {spread.angle !== 0 && " · 包装旋转 " + spread.angle + "°"}
                    {spread.windows.length > 0 && " · 实拍取景 " + spread.windows.length + " 处"}
                  </p>
                )}
                {!!spread?.rim_ids?.length && (
                  <p>
                    {spread.serving === "boat" ? "纸托" : "陶碗"}
                    内展示了底图中的
                    {spread.rim_ids.length} 处食品局部。
                    {table?.tiers === 2 ? "前排实物与器皿前沿共同遮住缺口" : "器皿前沿遮住缺口"}
                    ，未补画或复制颗粒。
                  </p>
                )}
                {table && (
                  <p>
                    {table.material === "glaze"
                      ? "釉面高光随主光方向变化"
                      : "纸面沿折痕呈现明暗变化"}
                    ，食品只调整明暗。器皿底部接触宽度 {table.contact} px，台面反射强度上限{" "}
                    {Math.round(table.reflection * 100)}%。
                  </p>
                )}
                {top.stage && !top.photo && !spread && (
                  <p>
                    成图采用{stageName(top)}与{surfaces[top.stage.surface]}
                    ，图形 {top.stage.layers} 层，光线倾角 {top.stage.angle}
                    °，台面从画面高度 {top.stage.horizon}% 附近开始。
                    {top.sampled_light ? "已采样模型空景光色。" : "使用本地光色。"}
                  </p>
                )}
                {evidence[0]?.fallback && <p>{evidence[0].fallback}，本轮仅用关键词检索。</p>}
                {evidence[0]?.encoder && (
                  <p>设计资料采用关键词与语义混合检索。下方分数表示资料和需求的匹配情况。</p>
                )}
                {evidence.map((ref) => (
                  <p key={ref.id}>
                    <b>{ref.title}</b>　{ref.guidance}
                    {ref.bm25 != null && (
                      <small>
                        关键词 BM25 {ref.bm25.toFixed(2)}
                        {ref.cosine != null && " · 语义余弦 " + ref.cosine.toFixed(3)}
                      </small>
                    )}
                  </p>
                ))}
              </details>
            ) : null}
          </div>
        );
      })}
      <small>
        {production
          ? "候选按排版时的主体占比、字形层次、视觉平衡、背景干扰与套图差异等进行本地评分。"
          : "按初次排版的主体占比、视觉平衡、清晰度与构图匹配度评分。"}
        {board?.options.length ? "单张排版满分 100，整套评分只用于同款比较。" : "满分 100。"}
        白底主图保留原貌，不参与评选。
      </small>
      {execution && (
        <small className="budget-note">
          {execution.requests ? (
            <>
              本轮模型请求 {execution.requests}/{execution.limits.requests} · 生图{" "}
              {execution.images}/{execution.limits.images} · Token{" "}
              {execution.tokens.toLocaleString()}/{execution.limits.tokens.toLocaleString()}
              {execution.estimated > 0 && "（含预估）"}
              {execution.failures > 0 && " · 请求失败 " + execution.failures + " 次"}
            </>
          ) : (
            "本轮未调用外部模型"
          )}
          {execution.blocked.length > 0 &&
            " · 已按预算拦截后续请求（" + execution.blocked.join("、") + "）"}
        </small>
      )}
    </details>
  );
}
export function Progress({ job }: { job?: Job }) {
  return (
    <div className="progress" role="status">
      <LoaderCircle className="spin" />
      <div>
        {job?.message || "正在理解你的需求…"}
        {job && <progress value={job.progress} max={100} />}
      </div>
      {job && <small>{job.progress}%</small>}
    </div>
  );
}
function CopyButton({ value }: { value: string }) {
  const [copied, set] = useState(false);
  return (
    <button
      className="icon"
      aria-label="复制回复"
      title="复制回复"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          set(true);
          setTimeout(() => set(false), 1600);
        } catch {
          window.prompt("复制以下文字", value);
        }
      }}
    >
      {copied ? <Check /> : <Copy />}
    </button>
  );
}
function Attachment({ turn }: { turn: Turn }) {
  const [zoom, enlarge] = useState(false);
  const [failed, setFailed] = useState(false);
  const preview = turn.preview_url;
  const source = preview || (turn.job?.state === "done" && cutoutURL(turn.job.id));
  const label = preview ? "商品底图" : "商品主体（历史底图未保存）";
  if (!source || failed) {
    return (
      <span className="file-note">
        <Images />
        {failed ? "底图加载失败" : "历史底图未保存"}
      </span>
    );
  }
  return (
    <>
      <button
        className="user-file"
        aria-label={"查看" + label}
        title={"查看" + label}
        onClick={() => enlarge(true)}
      >
        <img
          src={preview ? source + "?small=true" : source}
          alt={label}
          onError={() => setFailed(true)}
        />
        {!preview && <span>商品主体</span>}
      </button>
      {zoom && (
        <Dialog title={label} large close={() => enlarge(false)}>
          <img className="attachment-preview" src={source} alt={label} />
        </Dialog>
      )}
    </>
  );
}
export function Exchange({
  turn,
  planCard,
  referenced,
  preview,
  again,
  needsImage,
  last,
  suggest,
}: {
  turn: Turn;
  planCard?: ReactNode;
  referenced?: Result;
  preview: (p: Preview) => void;
  again: () => void;
  needsImage: boolean;
  last: boolean;
  suggest: (s: string) => void;
}) {
  const j = turn.job,
    done = j?.state === "done" && j.plan ? (j as Result) : null;
  const index = referenced?.plan.shots.findIndex((s) => s.kind === turn.reference?.kind) ?? -1;
  const requested = referenced?.plan.shots[index];
  const suggestions = done
    ? [
        done.plan.brief.style === "warm" ? "换成清透冷调" : "换成暖调影棚",
        "帮我想几个海报标题",
        done.plan.shots[2].text ? "第三张去掉文字" : "查看白底图",
      ]
    : ["本地助手", "自动选择"].includes(turn.model) && turn.answer.includes("这三组标题")
      ? ["用第一个", "用第二个", "用第三个"]
      : [];
  return (
    <div className="exchange">
      {(turn.attached || turn.prompt) && (
        <div className="user">
          {turn.attached && <Attachment turn={turn} />}
          {turn.prompt && <p>{turn.prompt}</p>}
        </div>
      )}
      <div className="assistant">
        <div className="author">
          <img src="/mark.svg" alt="" />
          智绘 Agent{" "}
          <small>
            {turn.model}
            {turn.run?.selection && (turn.attached || j) && (
              <>
                {" "}
                · {turn.run.selection.image} · {turn.run.selection.search}
              </>
            )}
          </small>
        </div>
        {turn.run && <ToolActivity run={turn.run} />}
        {turn.run?.state === "running" ? null : j && unfinished(j) ? (
          <Progress job={j} />
        ) : j?.state === "failed" || turn.run?.state === "failed" ? (
          <>
            <p className="failed">{j?.message || turn.run?.events.at(-1)?.detail || turn.answer}</p>
            <button className="mini" onClick={again}>
              {needsImage
                ? "恢复需求并选择底图"
                : turn.attached
                  ? "恢复底图和需求"
                  : "重新填写需求"}
            </button>
          </>
        ) : (
          <>
            <p>
              {done && turn.attached
                ? done.plan.creative
                  ? `${done.plan.profile.name}的四张图做好了。主海报采用${done.plan.creative.options.scene?.[0]?.title || stageName(done.plan.creative.story.scene)}，另有白底主图、卖点展示和细节特写。`
                  : done.plan.campaign === "snack"
                    ? `${done.plan.profile.name}的套图已完成，包含${styles[done.plan.brief.style]}海报、白底图、撞色海报和花叶细节图。`
                    : `${done.plan.profile.name}的四张图做好了。海报用了${styles[done.plan.brief.style]}，白底主图保留了商品原貌。`
                : turn.answer}
            </p>
            {turn.run?.report && <ReferenceReport run={turn.run} />}
            {planCard}
            {done && (
              <>
                <ReferenceReport job={done} />
                {turn.run?.memory && (
                  <details className="used-memory">
                    <summary>
                      <BookHeart />
                      沿用{turn.run.memory.sources.join("、")}
                      <ChevronDown />
                    </summary>
                    <span>{turn.run.memory.choices}</span>
                  </details>
                )}
                <CreativeReport job={done} />
                <div className="artifacts">
                  {done.plan.shots.map((shot, index) => (
                    <button
                      key={shot.kind}
                      onClick={() => preview({ result: done, index })}
                      aria-label={"查看" + shot.label}
                    >
                      <img src={file(done, shot, true)} alt={shot.label} />
                      <span>
                        {shot.label}
                        <ArrowUpRight />
                      </span>
                    </button>
                  ))}
                </div>
                <div className="artifact-tools">
                  <button className="mini" onClick={() => preview({ result: done, index: 0 })}>
                    <Maximize2 />
                    查看套图
                  </button>
                  <a className="mini" href={archiveURL(done.id)} download>
                    <Download />
                    下载套图
                  </a>
                  <WorkFeedback job={done.id} />
                  <span>4 张 · 1600 × 1600</span>
                </div>
                <details className="facts">
                  <summary>
                    <ChevronDown />
                    {done.plan.profile.name} · {done.plan.background}
                    {done.plan.review &&
                      (done.plan.review.status === "passed" ? " · 视觉复核通过" : " · 待人工核对")}
                    {done.plan.profile.warnings.length > 0 ? " · 查看提示" : ""}
                  </summary>
                  <p>
                    {done.plan.profile.source} · {done.plan.profile.method} ·{" "}
                    {done.plan.profile.original_size.join(" × ")} px
                  </p>
                  {done.plan.checks?.scene && (
                    <p>
                      海报主体长边占比 {Math.round(done.plan.checks.scene.long_edge * 100)}% ·
                      可见面积 {(done.plan.checks.scene.coverage * 100).toFixed(1)}%
                      {done.plan.checks.scene.source_match && " · 合成前景已核对"}
                    </p>
                  )}
                  {done.plan.review && (
                    <p>{[...done.plan.review.changes, done.plan.review.summary].join(" · ")}</p>
                  )}
                  {done.plan.profile.warnings.map((w) => (
                    <p key={w}>{w}</p>
                  ))}
                  <a href={cutoutURL(done.id)} download="商品主体.png">
                    <ArrowDownToLine />
                    下载透明主体
                  </a>
                </details>
              </>
            )}
            {referenced && requested && (
              <>
                <div className="artifacts single">
                  <button
                    onClick={() => preview({ result: referenced, index })}
                    aria-label={"放大" + requested.label}
                  >
                    <img src={file(referenced, requested, true)} alt={requested.label} />
                  </button>
                </div>
                <div className="artifact-tools">
                  <a
                    className="mini"
                    href={file(referenced, requested)}
                    download={requested.label + ".jpg"}
                  >
                    <Download />
                    下载{requested.label}
                  </a>
                  <a className="mini" href={archiveURL(referenced.id)} download>
                    <Download />
                    下载套图
                  </a>
                </div>
              </>
            )}
            {!done && !requested && <CopyButton value={turn.answer} />}
            {suggestions.length > 0 && last && (
              <div className="next-steps">
                {suggestions.map((t) => (
                  <button key={t} onClick={() => suggest(t)}>
                    {t}
                    <ArrowUpRight />
                  </button>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export function PreviewPane({
  active,
  close,
  save,
  select,
  reuse,
}: {
  active: Preview;
  close: () => void;
  save: (j: Result) => void;
  select: (i: number) => void;
  reuse: (withViews?: boolean) => void;
}) {
  const [edit, editing] = useState(false),
    [zoom, enlarge] = useState(false);
  const { result: j, index } = active,
    shot = j.plan.shots[index];
  const next = (step: number) => select((index + step + 4) % 4);
  useEffect(() => {
    const listener = (e: KeyboardEvent) => {
      if (edit || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLInputElement)
        return;
      if (e.key === "Escape" && !document.querySelector("dialog[open]")) close();
      if (e.key === "ArrowRight") next(1);
      if (e.key === "ArrowLeft") next(-1);
    };
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  });
  return (
    <aside className="preview-pane" aria-label="图片预览">
      <div className="row">
        <strong>{shot.label}</strong>
        <div className="inline">
          <button
            className="icon"
            title="放大图片"
            aria-label="放大图片"
            onClick={() => enlarge(true)}
          >
            <Maximize2 />
          </button>
          <button className="icon" aria-label="关闭预览" onClick={close}>
            <X />
          </button>
        </div>
      </div>
      <div className="pane-main">
        <button className="big-shot" onClick={() => enlarge(true)}>
          <img src={file(j, shot)} alt={shot.label} />
        </button>
        <div className="thumbs">
          {j.plan.shots.map((s, i) => (
            <button
              key={s.kind}
              aria-label={s.label}
              aria-pressed={index === i}
              onClick={() => select(i)}
            >
              <img src={file(j, s, true)} alt="" />
            </button>
          ))}
        </div>
        <div className="row">
          <div>
            <strong>{j.plan.profile.name}</strong>
            <small>1600 × 1600 px · JPG</small>
          </div>
          <a className="mini" download={shot.label + ".jpg"} href={file(j, shot)}>
            <Download />
            下载单张
          </a>
        </div>
        <div className="pane-actions">
          {shot.text && (
            <button className="mini" onClick={() => editing(true)}>
              <PencilLine />
              编辑文案
            </button>
          )}
          <a href={cutoutURL(j.id)} download="商品主体.png" className="mini">
            下载主体
          </a>
          <button className="mini" onClick={() => reuse()}>
            复用主体
          </button>
          <WorkFeedback job={j.id} />
          {j.plan.materials?.some(
            (m) => m.accepted && (m.role === "side" || m.role === "back"),
          ) && (
            <button className="mini" onClick={() => reuse(true)}>
              复用主体和视角
            </button>
          )}
        </div>
      </div>
      <a className="primary" href={archiveURL(j.id)} download>
        <Download />
        下载套图
      </a>
      {edit && shot.text && (
        <Editor
          job={j}
          shot={shot}
          close={() => editing(false)}
          save={(updated) => {
            save(updated);
            editing(false);
          }}
        />
      )}
      {zoom && (
        <Dialog title={shot.label} large close={() => enlarge(false)}>
          <img className="enlarged" src={file(j, shot)} alt={shot.label} />
          <div className="row">
            <button className="mini" onClick={() => next(-1)}>
              <ChevronLeft />
              上一张
            </button>
            <span>{index + 1} / 4</span>
            <button className="mini" onClick={() => next(1)}>
              下一张
              <ChevronRight />
            </button>
          </div>
        </Dialog>
      )}
    </aside>
  );
}
