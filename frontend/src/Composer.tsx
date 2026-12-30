import { useEffect, useState, type RefObject } from "react";
import { ArrowUp, Plus, X, LoaderCircle, PanelsTopLeft, Zap } from "lucide-react";
import { styles, roleNames, extraRoles, type ExtraRole, type Draft, type Style } from "./api";
import { canEnhance, ModelPicker, type PickerProps } from "./ModelPicker";

export function LocalPhoto({
  image,
  onSize,
}: {
  image: File;
  onSize?: (w: number, h: number) => void;
}) {
  const [src, url] = useState("");
  useEffect(() => {
    const path = URL.createObjectURL(image);
    url(path);
    return () => URL.revokeObjectURL(path);
  }, [image]);
  return src ? (
    <img
      src={src}
      alt={image.name}
      onLoad={({ currentTarget }) =>
        onSize?.(currentTarget.naturalWidth, currentTarget.naturalHeight)
      }
    />
  ) : null;
}
export function Composer({
  draft,
  setDraft,
  catalog,
  selection,
  select,
  send,
  focusRef,
  fileRef,
  choose,
  busy,
  home,
  error,
  editing,
}: {
  draft: Draft;
  setDraft: (d: Draft) => void;
  send: () => void;
  focusRef: RefObject<HTMLTextAreaElement>;
  fileRef: RefObject<HTMLInputElement>;
  choose: (image: File | File[], role?: ExtraRole | "master") => void;
  busy: boolean;
  home: boolean;
  error: string;
  editing?: string;
} & PickerProps) {
  useEffect(() => {
    const el = focusRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(156, el.scrollHeight) + "px";
  }, [draft.text, focusRef]);
  const [size, setSize] = useState<{ file: File; w: number; h: number }>();
  const canSend = !!(draft.text.trim() || draft.image) && !busy && !!selection;
  const editingPlan = editing && !draft.image;
  const instant = draft.creation === "instant";
  const cloudImage = selection && selection.image_model_id !== "local";
  const offline = !canEnhance(catalog, selection);
  return (
    <div className="compose-stack">
      <div className="composer">
        {draft.image && (
          <div className="upload-row">
            <div className="attachment">
              <LocalPhoto
                image={draft.image}
                onSize={(w, h) => setSize({ file: draft.image!, w, h })}
              />
              <button
                className="clear icon"
                onClick={() => setDraft({ text: draft.text, image: null })}
                aria-label="移除图片"
              >
                <X />
              </button>
            </div>
            <div className="upload-status">
              <strong>{instant ? "发送后直接制作四张图" : "先看四图方案，确认后再制作"}</strong>
              {size?.file === draft.image &&
                size &&
                Math.max(size.w, size.h) < 1200 &&
                !draft.viewSet && (
                  <small role="status" style={{ color: "#975213" }}>
                    仅 {size.w} × {size.h} px，放大后可能模糊。
                    {draft.master ? (
                      <>
                        已选 {draft.master.name}，核对通过后使用原片。
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => setDraft({ ...draft, master: undefined })}
                        >
                          移除原片
                        </button>
                      </>
                    ) : (
                      <label style={{ color: "#354dd7", cursor: "pointer" }}>
                        补充同一照片的高清原片
                        <input
                          type="file"
                          hidden
                          disabled={busy}
                          accept="image/png,image/jpeg,image/webp"
                          onChange={(e) => {
                            if (e.target.files?.[0]) choose(e.target.files[0], "master");
                            e.target.value = "";
                          }}
                        />
                      </label>
                    )}
                  </small>
                )}
              <small>
                {draft.enhanced && !offline
                  ? "在线策划可能发送对话、底图或缩略图，按所选服务计费。"
                  : cloudImage
                    ? "本地策划。正式出图时可能上传底图和参考图并产生费用。"
                    : "本地策划与合成，商品图留在本机。"}
              </small>
            </div>
          </div>
        )}
        {draft.image && (
          <div className="extra-photos" role="group" aria-label="同款附图">
            {draft.viewSet && draft.viewSet.roles.some((role) => !draft[role]) && (
              <div className="reused-views">
                <span>
                  沿用原作品的
                  {draft.viewSet.roles
                    .filter((role) => !draft[role])
                    .map((role) => roleNames[role])
                    .join("、")}
                </span>
                <button type="button" onClick={() => setDraft({ ...draft, viewSet: undefined })}>
                  取消复用
                </button>
              </div>
            )}
            <span>选填</span>
            {extraRoles.map((role) => {
              const label = roleNames[role];
              const image = draft[role];
              return (
                <div className="photo-slot" key={role}>
                  <label
                    title={
                      role === "loose"
                        ? "请用纯色背景，实物之间留出空隙"
                        : role === "detail"
                          ? "同款商品的细节近照"
                          : "同款商品的完整" + label + "，请用纯色或透明背景"
                    }
                  >
                    <input
                      type="file"
                      aria-label={label}
                      accept="image/jpeg,image/webp,image/png"
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        if (file) choose(file, role);
                        e.target.value = "";
                      }}
                    />
                    {image ? <LocalPhoto image={image} /> : <Plus />}
                    {!image && label}
                  </label>
                  {image && (
                    <select
                      className="view-role"
                      aria-label={label + "用途"}
                      value={role}
                      onChange={(e) => {
                        const dest = e.target.value as ExtraRole;
                        setDraft({ ...draft, [dest]: image, [role]: draft[dest] });
                      }}
                    >
                      {extraRoles.map((key) => (
                        <option key={key} value={key}>
                          {roleNames[key]}
                        </option>
                      ))}
                    </select>
                  )}
                  {image && (
                    <button
                      type="button"
                      aria-label={"移除" + label}
                      onClick={() => setDraft({ ...draft, [role]: undefined })}
                    >
                      <X />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
        {draft.image && (
          <div className="poster-tones" role="group" aria-label="整套色调">
            <span>整套风格</span>
            {([undefined, "warm", "garden", "cool"] as const).map((style: Style | undefined) => (
              <button
                type="button"
                key={style || "auto"}
                disabled={busy}
                aria-pressed={draft.style === style}
                onClick={() => setDraft({ ...draft, style })}
              >
                {style && <i className={style} aria-hidden="true" />}
                {style ? styles[style] : "自动搭配"}
              </button>
            ))}
          </div>
        )}
        {draft.image && (
          <div className="creation-choices">
            <div role="group" aria-label="出图方式">
              <button
                type="button"
                aria-pressed={!instant}
                disabled={busy}
                onClick={() => setDraft({ ...draft, creation: "preview" })}
              >
                <PanelsTopLeft />
                先看方案
              </button>
              <button
                type="button"
                aria-pressed={instant}
                disabled={busy}
                onClick={() => setDraft({ ...draft, creation: "instant" })}
              >
                <Zap />
                一键出图
              </button>
            </div>
            <label
              title={offline ? "请先选择在线模型或联网检索" : "使用所选模型和检索方式辅助策划"}
            >
              <input
                type="checkbox"
                checked={!!draft.enhanced && !offline}
                disabled={busy || offline}
                onChange={(event) => setDraft({ ...draft, enhanced: event.target.checked })}
              />
              在线增强
            </label>
          </div>
        )}
        <textarea
          ref={focusRef}
          aria-label="消息"
          rows={1}
          maxLength={editingPlan ? 500 : 2000}
          placeholder={
            draft.image
              ? "可留空，或补充品名、卖点…"
              : editingPlan
                ? "例如，整套换成暖调，细节图去掉文字…"
                : home
                  ? "拖入商品底图，或先说说你的想法…"
                  : "继续描述想法，或告诉我哪里需要调整…"
          }
          value={draft.text}
          onChange={(e) => setDraft({ ...draft, text: e.target.value })}
          onKeyDown={(e) => {
            if (
              e.key === "Enter" &&
              !e.shiftKey &&
              !e.nativeEvent.isComposing &&
              e.keyCode !== 229
            ) {
              e.preventDefault();
              if (canSend) {
                send();
              }
            }
          }}
        />
        <div className="compose-row">
          <input
            hidden
            type="file"
            multiple
            accept="image/jpeg,image/webp,image/png"
            aria-label="选择底图"
            ref={fileRef}
            onChange={(e) => {
              choose(Array.from(e.target.files || []));
              e.target.value = "";
            }}
          />
          <button
            className="icon add"
            title="上传商品底图"
            aria-label="上传商品底图"
            onClick={() => {
              fileRef.current?.click();
            }}
          >
            <Plus />
          </button>
          <span className="rule" />
          {editingPlan ? (
            <span className="draft-context">正在调整 · {editing}</span>
          ) : (
            <ModelPicker {...{ catalog, selection, select, busy }} />
          )}
          <button
            className="icon send"
            disabled={!canSend}
            title="发送 · Enter"
            aria-label="发送"
            onClick={() => {
              send();
            }}
          >
            {busy ? <LoaderCircle className="spin" /> : <ArrowUp />}
          </button>
        </div>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
    </div>
  );
}
