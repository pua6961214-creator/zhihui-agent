import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Image, MessageSquare, Search } from "lucide-react";
import type { ModelCatalog, ModelSelection } from "./api";

const fields = [
  { key: "chat_model_id", list: "chat_models", label: "对话模型", Icon: MessageSquare },
  { key: "image_model_id", list: "image_models", label: "生图模型", Icon: Image },
  { key: "search_mode", list: "search_modes", label: "检索模式", Icon: Search },
] as const;

type Field = keyof ModelSelection;
export const selectionKey = "mopian.selection.v2";

export function canEnhance(catalog: ModelCatalog | null, selection: ModelSelection | null) {
  if (!selection || !catalog) return false;
  const chat =
    selection.chat_model_id === "auto"
      ? catalog.chat_models.some((m) => !["auto", "local"].includes(m.id))
      : selection.chat_model_id !== "local";
  return (
    chat ||
    selection.image_model_id !== "local" ||
    (["auto", "web"].includes(selection.search_mode) &&
      catalog.search_modes.some((m) => m.id === "web"))
  );
}

export function restoreSelection(catalog: ModelCatalog): ModelSelection {
  const safe = { chat_model_id: "local", image_model_id: "local", search_mode: "off" };
  const raw = localStorage.getItem(selectionKey);
  if (raw !== null) {
    try {
      const saved = JSON.parse(raw);
      for (const { key, list } of fields) {
        if (catalog[list].some(({ id }) => id === saved?.[key])) safe[key] = saved[key];
      }
    } catch {
      // 存储不可读时保留离线组合。
    }
    return safe;
  }
  const legacy = localStorage.getItem("mopian.model");
  const off = localStorage.getItem("mopian.search") === "off";
  if (!legacy) return off ? safe : catalog.defaults;
  if (legacy === "local" || legacy === "public") {
    const local = catalog.search_modes.some(({ id }) => id === "local");
    return {
      ...safe,
      search_mode: off ? "off" : legacy === "public" ? "auto" : local ? "local" : "off",
    };
  }
  if (!catalog.chat_models.some(({ id }) => id === legacy)) return safe;
  return { ...catalog.defaults, chat_model_id: legacy, ...(off && { search_mode: "off" }) };
}

function describe(key: Field, id: string, catalog: ModelCatalog) {
  if (key === "chat_model_id") {
    if (id === "local") return "在本机理解常用制图指令";
    if (id === "auto") return "使用服务端推荐的对话模型";
    return "结合最近对话理解需求、调用工具";
  }
  if (key === "image_model_id") {
    if (id === "local") return "本机排版合成，不调用云端生图";
    if (id === "edit") return "结合商品底图和可用参考图生成场景";
    return "生成场景背景，保留原商品主体";
  }
  if (id === "local") return "只查商品主体库和设计库";
  if (id === "web") return "跳过双库，直接从线上查找参考";
  if (id === "off") return "跳过参考图检索与分析";
  const modes = catalog.search_modes.map((item) => item.id);
  if (!modes.includes("web"))
    return modes.includes("local") ? "使用已启用的本地向量库" : "当前没有启用检索来源";
  return modes.includes("local") ? "先查双库，样本不足时联网补充" : "使用已启用的线上来源";
}

export type PickerProps = {
  catalog: ModelCatalog | null;
  selection: ModelSelection | null;
  select: (value: ModelSelection) => void;
  busy: boolean;
};

export function ModelPicker({ catalog, selection, select, busy }: PickerProps) {
  const [open, setOpen] = useState<Field | null>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (!open) return;
    if (busy) {
      setOpen(null);
      return;
    }
    const outside = (e: Event) => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(null);
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    menu.current
      ?.querySelector<HTMLButtonElement>('[aria-checked="true"]')
      ?.focus({ preventScroll: true });
    menu.current?.querySelector('[aria-checked="true"]')?.scrollIntoView({ block: "nearest" });
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open, busy]);

  function close() {
    setOpen(null);
    trigger.current?.focus({ preventScroll: true });
  }
  return (
    <div
      className="pickers"
      ref={wrap}
      onKeyDown={(e) => {
        if (open && e.key === "Escape") {
          e.preventDefault();
          close();
        }
      }}
    >
      {fields.map(({ key, list, label, Icon }) => {
        const items = catalog?.[list] ?? [];
        const current = items.find((item) => item.id === selection?.[key]);
        const expanded = open === key;
        const title = label + " · " + (current?.name ?? "加载中");
        return (
          <div className="picker" key={key}>
            <button
              className="choice"
              title={title}
              aria-label={title}
              aria-expanded={expanded}
              aria-haspopup="menu"
              aria-controls={expanded ? key + "-menu" : undefined}
              disabled={!current || busy}
              onClick={(e) => {
                trigger.current = e.currentTarget;
                setOpen(expanded ? null : key);
              }}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                  e.preventDefault();
                  trigger.current = e.currentTarget;
                  setOpen(key);
                }
              }}
            >
              <Icon />
              <span>
                <small>
                  {label}
                  <ChevronDown />
                </small>
                <b>{current?.name ?? "加载中"}</b>
              </span>
            </button>
            {expanded && selection && catalog && (
              <div
                ref={menu}
                className="popup models"
                id={key + "-menu"}
                role="menu"
                aria-label={label}
                onKeyDown={(e) => {
                  const buttons = Array.from(e.currentTarget.querySelectorAll("button"));
                  const i = buttons.indexOf(document.activeElement as HTMLButtonElement);
                  const next: Record<string, number> = {
                    ArrowDown: i + 1,
                    ArrowUp: i - 1,
                    Home: 0,
                    End: buttons.length - 1,
                  };
                  if (e.key in next) {
                    e.preventDefault();
                    buttons[(next[e.key] + buttons.length) % buttons.length].focus();
                  }
                  if (e.key === "Tab") setOpen(null);
                }}
              >
                <small>{label}</small>
                {items.map(({ id, name }) => {
                  const active = id === selection[key];
                  return (
                    <button
                      key={id}
                      role="menuitemradio"
                      aria-checked={active}
                      tabIndex={-1}
                      onClick={() => {
                        select({ ...selection, [key]: id });
                        close();
                      }}
                    >
                      <span>
                        {name}
                        <small>{describe(key, id, catalog)}</small>
                      </span>
                      {active && <Check />}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
