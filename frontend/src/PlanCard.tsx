import { useState } from "react";
import { AlertCircle, Check, ImagePlus, LoaderCircle } from "lucide-react";
import { styles, type DesignDraft, type DraftShot, type Style } from "./api";
import "./plan.css";

const anchors = {
  auto: "自动布局",
  left: "靠左",
  center: "居中",
  right: "靠右",
};
const fields = ["headline", "subtitle", "hidden", "anchor"] as const;
export type PlanAction = "save" | "confirm" | "cancel" | "message";

export function planChanges(original: DesignDraft, next: DesignDraft) {
  const shots: Record<string, Record<string, unknown>> = {};
  for (const shot of next.shots) {
    const before = original.shots.find((s) => s.kind === shot.kind)!;
    const changed = fields.filter((key) => before[key] !== shot[key]);
    if (changed.length)
      shots[shot.kind] = Object.fromEntries(changed.map((key) => [key, shot[key]]));
  }
  const style = next.style !== original.style ? next.style : undefined;
  return style || Object.keys(shots).length ? { style, shots } : null;
}

function Thumbnail({ shot, url }: { shot: DraftShot; url: string }) {
  const position = shot.anchor === "auto" ? shot.placement : shot.anchor;
  return (
    <span
      className={["plan-thumb", shot.kind, "at-" + position, shot.hidden ? "plain" : ""].join(" ")}
    >
      <img alt="" src={url} />
      {!shot.hidden && (
        <span className="plan-copy">
          <b>{shot.headline}</b>
          <span>{shot.subtitle}</span>
        </span>
      )}
    </span>
  );
}

type Props = {
  original: DesignDraft;
  value: DesignDraft;
  change: (plan: DesignDraft) => void;
  act: (action: PlanAction) => void;
  busy: boolean;
  saving: boolean;
};

export function PlanCard({ original, value, change, act, busy, saving }: Props) {
  const [index, select] = useState(0);
  const [canceling, cancel] = useState(false);
  const shot = value.shots[index];
  const white = shot.kind === "white";
  const dirty = !!planChanges(original, value);
  const missing = value.shots.find((s) => !s.hidden && !s.headline.trim());
  const expiry = new Date(value.expires * 1000).toLocaleString("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  function revise(edit: Partial<DraftShot>) {
    change({
      ...value,
      shots: value.shots.map((s, i) => (i === index ? { ...s, ...edit } : s)),
    });
  }
  if (value.task)
    return (
      <div className="plan-submitted">
        <Check /> 第 {value.version} 版已确认，正在制作四张图
      </div>
    );
  return (
    <section className="plan-card" aria-label="待确认的四图方案">
      <div className="plan-heading">
        <span className="plan-logo">
          <ImagePlus />
        </span>
        <div>
          <h3>{value.product} · 四图方案</h3>
          <small>
            {value.enhanced ? "在线增强" : "本地策划"} · 第 {value.version} 版 · 分镜示意
          </small>
        </div>
        <span className="plan-status" role="status">
          {saving ? (
            <>
              <LoaderCircle className="spin" />
              处理中
            </>
          ) : dirty ? (
            "有修改待保存"
          ) : value.problem ? (
            "需要调整"
          ) : (
            "待确认"
          )}
        </span>
      </div>
      {value.problem && (
        <div className="plan-warning" role="alert">
          <AlertCircle />
          {value.problem}
        </div>
      )}
      <div className={"plan-grid tone-" + value.style} role="group" aria-label="选择要修改的图片">
        {value.shots.map((s, i) => (
          <button
            type="button"
            key={s.kind}
            aria-pressed={index === i}
            aria-label={s.label}
            onClick={() => select(i)}
          >
            <Thumbnail shot={s} url={value.preview_url} />
            <span className="plan-caption">
              {index === i && <Check />}
              {s.label}
            </span>
          </button>
        ))}
      </div>
      <fieldset disabled={busy} className="plan-editor">
        <div className="plan-fields">
          <label>
            整套风格
            <select
              value={value.style}
              onChange={(e) => change({ ...value, style: e.target.value as Style })}
            >
              {Object.entries(styles).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <label>
            本图主体位置
            <select
              disabled={white}
              value={white ? "center" : shot.anchor}
              onChange={(e) => revise({ anchor: e.target.value as DraftShot["anchor"] })}
            >
              {Object.entries(anchors).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
        </div>
        {white ? (
          <div className="plan-white">白底主图固定为纯白无字，商品居中展示。</div>
        ) : (
          <>
            <div className="plan-text-row">
              <strong>{shot.label}文案</strong>
              <label>
                <input
                  type="checkbox"
                  checked={shot.hidden}
                  onChange={(e) => revise({ hidden: e.target.checked })}
                />
                隐藏文字
              </label>
            </div>
            <div className="plan-fields">
              {(["headline", "subtitle"] as const).map((key) => {
                const label = key === "headline" ? "主标题" : "副标题";
                const max = key === "headline" ? 16 : 36;
                return (
                  <label key={key}>
                    <span>
                      {label}
                      <small>
                        {shot[key].length} / {max}
                      </small>
                    </span>
                    <input
                      aria-label={label}
                      type="text"
                      value={shot[key]}
                      maxLength={max}
                      disabled={shot.hidden}
                      placeholder={key === "headline" ? "输入主标题" : "选填"}
                      onChange={(e) => revise({ [key]: e.target.value })}
                    />
                  </label>
                );
              })}
            </div>
          </>
        )}
        {missing && <div className="plan-warning">{missing.label}需要主标题，也可以隐藏文字。</div>}
        {value.last_edit && !dirty && (
          <div className="plan-last">
            <Check />
            {value.last_edit}
          </div>
        )}
        <div className="plan-note">
          使用{value.image_name} · 保存至{expiry}
          {value.plate_ready && value.style === original.style
            ? " · 继续使用已有背景"
            : value.online_image
              ? value.plate_ready
                ? " · 更换风格需重新生成背景，可能再次计费"
                : " · 出图时可能上传商品素材，费用以服务商为准"
              : ""}
        </div>
        {canceling ? (
          <div className="plan-actions">
            <strong>删除方案和临时素材？</strong>
            <button type="button" onClick={() => cancel(false)}>
              保留
            </button>
            <button type="button" className="discard" onClick={() => act("cancel")}>
              确认删除
            </button>
          </div>
        ) : (
          <div className="plan-actions">
            <button type="button" className="cancel-plan" onClick={() => cancel(true)}>
              取消方案
            </button>
            {dirty && (
              <button
                type="button"
                className="save-plan"
                disabled={!!missing}
                onClick={() => act("save")}
              >
                保存修改
              </button>
            )}
            <button
              type="button"
              className="produce-plan"
              disabled={!!missing || (!!value.problem && !dirty)}
              onClick={() => act("confirm")}
            >
              {dirty ? "保存并确认出图" : "确认出图"}
            </button>
          </div>
        )}
      </fieldset>
    </section>
  );
}
