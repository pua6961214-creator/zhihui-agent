import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  PanelLeft,
  SquarePen,
  ImagePlus,
  LayoutGrid,
  Images,
  ChevronDown,
} from "lucide-react";
import {
  api,
  ApiError,
  blank,
  extraRoles,
  type ExtraRole,
  cutoutURL,
  errorMessage,
  styles,
  unfinished,
  type Draft,
  type DesignDraft,
  type ModelCatalog,
  type ModelSelection,
  type Thread,
  type Conversation,
  type Result,
  type RunEvent,
  type Turn,
} from "./api";
import { canEnhance, restoreSelection, selectionKey } from "./ModelPicker";
import { StudioHome } from "./StudioHome";
import { Composer, LocalPhoto } from "./Composer";
import { PlanCard, planChanges, type PlanAction } from "./PlanCard";
import { Exchange, PreviewPane, Progress, type Preview } from "./Artifacts";
import { Sidebar, Library, SearchDialog, DeleteThread, Guide, type Modal } from "./Sidebar";
import "./studio.css";
import "./references.css";
import "./home.css";
import { MemoryProvider, MemoryPanel, MemoryStatus, useMemory } from "./DesignMemory";

const isNarrow = () => matchMedia("(max-width:800px)").matches;
const routeId = () => location.hash.match(/^#chat\/([a-f0-9]{32})$/)?.[1] || "";

function App() {
  const memory = useMemory();
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [selection, setSelection] = useState<ModelSelection | null>(null);
  function select(value: ModelSelection) {
    setSelection(value);
    if (!canEnhance(catalog, value)) write((d) => ({ ...d, enhanced: false }));
    localStorage.setItem(selectionKey, JSON.stringify(value));
  }
  const [threads, list] = useState<Thread[]>([]);
  const [conversation, display] = useState<Conversation | null>(null);
  const [draft, write] = useState<Draft>(blank);
  const [edited, editPlan] = useState<DesignDraft | null>(null);
  const [saving, savePlan] = useState("");
  const [pending, queue] = useState<Draft | null>(null);
  // 仅在当前页面保留最近一次未完成提交的原图。不写浏览器存储，不自动重发。
  const [retryFile, keepFile] = useState<(Draft & { runId: string }) | null>(null);
  const [modal, show] = useState<Modal>(null);
  const [deleting, confirmDelete] = useState<Thread | null>(null);
  const [preview, inspect] = useState<Preview | null>(null);
  const [error, warn] = useState("");
  const [drag, dragging] = useState(false);
  const [side, sidebar] = useState(
    !isNarrow() && localStorage.getItem("mopian.sidebar") !== "closed",
  );
  const [scrollHint, scrollable] = useState(false);
  const focusRef = useRef<HTMLTextAreaElement>(null),
    fileRef = useRef<HTMLInputElement>(null),
    feed = useRef<HTMLDivElement>(null),
    listVersion = useRef(0),
    serial = useRef(0);
  const last = conversation?.turns.at(-1);
  useEffect(() => {
    if (last?.run?.state === "done" && last.prompt.includes("记住")) void memory.refresh();
  }, [last?.run?.id, last?.run?.state]);
  useEffect(() => {
    if (last?.run?.state === "done") keepFile(null);
  }, [last?.run?.id, last?.run?.state]);
  const activeRun = last?.run?.state === "running" ? last.run : undefined;
  const running = !!activeRun || unfinished(last?.job || null);
  const busy = !!pending || running || !!saving;
  const plans =
    conversation?.turns.flatMap((t) => (t.draft && !t.draft.task ? [t.draft] : [])) ?? [];
  const activePlan =
    plans.find((p) => p.id === edited?.id) ?? (last?.job ? undefined : plans.at(-1));
  const background = threads.some((t) => t.running && t.id !== conversation?.id);
  const versions = new Map(
    conversation?.turns.flatMap((t) =>
      t.job?.state === "done" && t.job.plan ? [[t.job.id, t.job as Result] as const] : [],
    ),
  );
  const home = !conversation && !pending;
  const close = () => show(null);
  const latest = Array.from(versions.values()).at(-1)?.plan;
  const title = latest
    ? latest.profile.name + " · " + styles[latest.brief.style]
    : threads.find((t) => t.id === conversation?.id)?.title ||
      conversation?.turns[0]?.prompt ||
      "新对话";
  async function refresh() {
    const version = ++listVersion.current;
    try {
      const items = await api<Thread[]>("threads");
      if (version === listVersion.current) list(items);
    } catch (e) {
      if (version === listVersion.current) warn(errorMessage(e));
    }
  }
  function removed(id: string) {
    confirmDelete(null);
    list((items) => items.filter((t) => t.id !== id));
    if (conversation?.id === id || routeId() === id) {
      window.history.replaceState(null, "", location.pathname);
      void load("");
    }
    void refresh();
  }
  const bottom = () => {
    const el = feed.current;
    if (el) el.scrollTop = el.scrollHeight;
  };
  function sideToggle() {
    if (!isNarrow()) localStorage.setItem("mopian.sidebar", side ? "closed" : "open");
    sidebar(!side);
  }
  function navigate(id: string) {
    const hash = id ? "#chat/" + id : "";
    if (location.hash !== hash) window.history.pushState(null, "", location.pathname + hash);
  }
  async function load(id: string, art?: Result) {
    const key = ++serial.current;
    close();
    warn("");
    inspect(null);
    write(blank);
    editPlan(null);
    savePlan("");
    queue(null);
    keepFile(null);
    scrollable(false);
    if (isNarrow()) sidebar(false);
    if (!id) {
      display(null);
      navigate("");
      if (art) inspect({ result: art, index: 0 });
      else focusRef.current?.focus();
      return;
    }
    try {
      const item = await api<Conversation>("threads/" + id);
      if (key !== serial.current) return;
      display(item);
      navigate(id);
      if (art) inspect({ result: art, index: 0 });
      requestAnimationFrame(bottom);
    } catch (e) {
      if (key === serial.current) {
        warn(errorMessage(e));
        navigate("");
        display(null);
      }
    }
  }
  function appendPhotos(input: FileList) {
    const photos = Array.from(input);
    if (!draft.image) {
      choose(photos);
      return;
    }
    const free = extraRoles.filter((role) => !draft[role]);
    if (photos.length > 0 && photos.length <= free.length) {
      choose(photos, free[0]);
      return;
    }
    if (photos.length) warn("如需替换图片，请点击对应素材或先移除底图。");
  }
  function choose(input: File | File[], role?: ExtraRole | "master") {
    const files = Array.isArray(input) ? input : [input];
    if (!files.length) return;
    if (files.length > 5) {
      warn("最多上传 5 张，依次为商品底图、散装、细节、侧面、背面。");
      return;
    }
    if (files.some((f) => !["image/png", "image/jpeg", "image/webp"].includes(f.type))) {
      warn("请使用 JPG、PNG 或 WebP 图片。");
      return;
    }
    const next: Draft = { ...draft };
    if (!role) {
      next.viewSet = undefined;
      next.image = files[0];
      next.master = undefined;
      for (const [i, key] of extraRoles.entries()) next[key] = files[i + 1];
    } else if (files.length === 1) {
      next[role] = files[0];
    } else {
      const free = extraRoles.filter((key) => !next[key]);
      files.forEach((file, i) => {
        next[free[i]] = file;
      });
    }
    if (
      files.some((f) => f.size > 16777216) ||
      extraRoles.reduce(
        (sum, key) => sum + (next[key]?.size || 0),
        (next.image?.size || 0) + (next.master?.size || 0),
      ) > 33554432
    ) {
      warn("单张图片最多 16 MB，合计最多 32 MB。");
      return;
    }
    warn("");
    write(next);
    focusRef.current?.focus();
  }
  function suggest(text: string) {
    write((v) => ({ ...v, text }));
    warn("");
    focusRef.current?.focus();
  }
  function retryImage(turn: Turn) {
    return draft.image ?? (retryFile && retryFile.runId === turn.run?.id ? retryFile.image : null);
  }
  function restore(turn: Turn) {
    const image = turn.attached ? retryImage(turn) : draft.image;
    const original =
      retryFile && retryFile.runId === turn.run?.id && image === retryFile.image
        ? retryFile
        : draft;
    write({
      text: turn.prompt,
      image,
      loose: original.loose,
      detail: original.detail,
      side: original.side,
      back: original.back,
      viewSet: original.viewSet,
      style: original.style,
      enhanced: original.enhanced,
      creation: original.creation,
    });
    if (turn.attached && !image) {
      warn("已恢复需求，请重新选择商品底图后发送。");
      fileRef.current?.click();
    } else {
      warn("");
      focusRef.current?.focus();
    }
  }
  async function example() {
    close();
    if (isNarrow()) sidebar(false);
    try {
      const data = await fetch("/api/sample");
      if (!data.ok) throw new Error("示例商品读取失败");
      choose(new File([await data.blob()], "耳机示例.png", { type: "image/png" }));
      suggest("为这款头戴式耳机做一套自然光影风格的商品图，突出柔和配色、弧形头梁。");
    } catch (e) {
      warn(errorMessage(e));
    }
  }
  async function reuse(withViews = false) {
    if (!preview) return;
    const j = preview.result;
    try {
      const response = await fetch(cutoutURL(j.id));
      if (!response.ok) throw new Error("主体暂不可用");
      const image = new File([await response.blob()], j.plan.profile.name + ".png", {
        type: "image/png",
      });
      const roles = (j.plan.materials ?? [])
        .filter((m) => m.accepted && (m.role === "side" || m.role === "back"))
        .map((m) => m.role);
      if (!withViews && image.size > 16777216) throw new Error("主体超过 16 MB，请重新上传。");
      write((v) => ({
        text: v.text,
        style: v.style,
        image,
        viewSet: withViews ? { id: j.id, roles } : undefined,
      }));
      warn("");
      inspect(null);
    } catch (e) {
      warn(errorMessage(e));
    }
  }
  async function actOnPlan(plan: DesignDraft, action: PlanAction) {
    if (!conversation || busy) return;
    const key = ++serial.current;
    const thread = conversation.id;
    const path = "drafts/" + plan.id;
    savePlan(plan.id);
    warn("");
    let item = conversation;
    let version = plan.version;
    const request = (method: string, extra = {}) =>
      api<Conversation>(path + (method === "POST" ? "/confirm" : ""), {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ thread, version, ...extra }),
      });
    try {
      if (edited?.id === plan.id && edited.version !== plan.version) {
        throw new ApiError("方案已更新，请查看最新内容后再修改。", 409);
      }
      const changes = edited?.id === plan.id ? planChanges(plan, edited) : null;
      if (changes && action !== "cancel") {
        item = await request("PATCH", changes);
        if (serial.current !== key) return;
        const saved = item.turns.find((t) => t.draft?.id === plan.id)?.draft;
        if (!saved) throw new Error("方案已失效，请重新打开对话。");
        version = saved.version;
        display(item);
        editPlan(null);
      }
      if (action === "message") item = await request("PATCH", { message: draft.text.trim() });
      if (action === "cancel") item = await request("DELETE");
      if (action === "confirm") item = await request("POST");
      if (key !== serial.current) return;
      if (action === "message") write(blank);
      editPlan(null);
      display(item);
      if (action === "confirm") requestAnimationFrame(bottom);
      void refresh();
    } catch (e) {
      if (key !== serial.current) return;
      warn(errorMessage(e));
      if (e instanceof TypeError || (e instanceof ApiError && [404, 409].includes(e.status))) {
        // 确认响应丢失时只读取服务端状态，不自动重复付费请求。
        const fresh = await api<Conversation>("threads/" + thread).catch(() => null);
        if (key === serial.current && fresh) {
          display(fresh);
          editPlan(null);
        }
      }
    } finally {
      if (key === serial.current) savePlan("");
    }
  }
  async function send() {
    if (busy || !selection) return;
    if (activePlan && !draft.image && draft.text.trim()) {
      return actOnPlan(activePlan, "message");
    }
    const key = ++serial.current;
    const text = draft.text.trim();
    if (!text && !draft.image) return;
    const outgoing = { ...draft, text };
    const form = new FormData();
    form.set("message", text);
    if (conversation) form.set("thread", conversation.id);
    if (draft.image && draft.viewSet) form.set("view_job", draft.viewSet.id);
    else if (draft.image) form.set("image", draft.image);
    if (draft.image && !draft.viewSet && draft.master) form.set("master", draft.master);
    for (const role of extraRoles) {
      const file = draft[role];
      if (draft.image && file) form.set(role, file);
    }
    if (draft.image && draft.style) form.set("style", draft.style);
    if (draft.image) {
      form.set("creation_mode", draft.creation ?? "preview");
      form.set(
        "planning_mode",
        draft.enhanced && canEnhance(catalog, selection) ? "online" : "local",
      );
    }
    form.set("chat_model_id", selection.chat_model_id);
    form.set("image_model_id", selection.image_model_id);
    form.set("search_mode", selection.search_mode);
    queue(outgoing);
    write(blank);
    warn("");
    inspect(null);
    scrollable(false);
    try {
      const item = await api<Conversation>("runs", {
        method: "POST",
        body: form,
      });
      if (serial.current !== key) return;
      const run = item.turns.at(-1)?.run;
      keepFile(
        outgoing.image && run && run.state !== "done" ? { ...outgoing, runId: run.id } : null,
      );
      display(item);
      navigate(item.id);
      void refresh();
    } catch (e) {
      if (key === serial.current) {
        warn(errorMessage(e));
        write(draft);
      }
    } finally {
      if (key === serial.current) queue(null);
    }
  }
  useEffect(() => {
    api<ModelCatalog>("model-options")
      .then((options) => {
        setCatalog(options);
        setSelection(restoreSelection(options));
      })
      .catch((e) => warn("模型目录加载失败，请刷新后重试。" + errorMessage(e)));
    void refresh();
    if (routeId()) void load(routeId());
    const pop = () => {
      void load(routeId());
    };
    const match = matchMedia("(max-width:800px)");
    const resize = () =>
      sidebar(!match.matches && localStorage.getItem("mopian.sidebar") !== "closed");
    window.addEventListener("popstate", pop);
    match.addEventListener("change", resize);
    return () => {
      window.removeEventListener("popstate", pop);
      match.removeEventListener("change", resize);
    };
  }, []);
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (document.querySelector("dialog[open]")) return;
      if (e.key === "Escape" && isNarrow()) sidebar(false);
      if (modal || pending || !(e.metaKey || e.ctrlKey)) return;
      if (e.key.toLowerCase() === "k") {
        e.preventDefault();
        show("find");
      }
      if (e.shiftKey && e.key.toLowerCase() === "o") {
        e.preventDefault();
        void load("");
      }
    };
    const paste = (e: ClipboardEvent) => {
      if (modal || document.querySelector("dialog[open]")) return;
      if (e.clipboardData?.files.length) {
        e.preventDefault();
        appendPhotos(e.clipboardData.files);
      }
    };
    document.addEventListener("keydown", keys);
    document.addEventListener("paste", paste);
    return () => {
      document.removeEventListener("keydown", keys);
      document.removeEventListener("paste", paste);
    };
  }, [modal, pending, draft]);
  useEffect(() => {
    if (!running || !conversation) return;
    if (activeRun) {
      const id = activeRun.id;
      const thread = conversation.id;
      let closed = false;
      let timer: number | undefined;
      let source: EventSource | undefined;
      let cursor = activeRun.events.at(-1)?.seq ?? 0;
      // 连接不可用时只读取快照，不重发用户消息。
      async function sync() {
        try {
          const item = await api<Conversation>("threads/" + thread);
          if (closed) return;
          const run = item.turns.at(-1)?.run;
          if (run?.id !== id || run.state !== "running") {
            display(item);
            void refresh();
            return;
          }
          display(item);
          cursor = run.events.at(-1)?.seq ?? 0;
          subscribe();
        } catch {
          if (!closed) timer = window.setTimeout(sync, 1600);
        }
      }
      function subscribe() {
        if (closed) return;
        if (!window.EventSource) {
          timer = window.setTimeout(sync, 700);
          return;
        }
        const stream = new EventSource("/api/runs/" + id + "/events?after=" + cursor);
        source = stream;
        const reconnect = (delay: number) => {
          stream.close();
          if (closed || source !== stream) return;
          source = undefined;
          timer = window.setTimeout(sync, delay);
        };
        stream.onerror = () => reconnect(850);
        stream.onmessage = (message) => {
          if (closed || source !== stream) return;
          const event: RunEvent = JSON.parse(message.data);
          if (event.seq <= cursor) return;
          if (
            event.seq !== cursor + 1 ||
            event.type === "RUN_FINISHED" ||
            event.type === "RUN_ERROR"
          ) {
            reconnect(0);
            return;
          }
          cursor = event.seq;
          display((prev) =>
            prev?.id === thread
              ? {
                  ...prev,
                  turns: prev.turns.map((turn) =>
                    turn.run?.id === id
                      ? {
                          ...turn,
                          run: {
                            ...turn.run,
                            events: [...turn.run.events, event],
                          },
                        }
                      : turn,
                  ),
                }
              : prev,
          );
        };
      }
      subscribe();
      return () => {
        closed = true;
        source?.close();
        window.clearTimeout(timer);
      };
    }
    let timer: number,
      active = true;
    async function poll(id: string) {
      try {
        const item = await api<Conversation>("threads/" + id);
        if (!active) return;
        display(item);
        if (!unfinished(item.turns.at(-1)?.job || null)) {
          void refresh();
          return;
        }
        timer = window.setTimeout(() => poll(id), 570);
      } catch (e) {
        if (active) {
          warn(errorMessage(e));
          timer = window.setTimeout(() => poll(id), 2500);
        }
      }
    }
    timer = window.setTimeout(() => poll(conversation.id), 350);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [conversation?.id, running, activeRun?.id]);
  useEffect(() => {
    if (!background) return;
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => clearInterval(timer);
  }, [background]);
  useEffect(() => {
    if (scrollHint) return;
    const frame = requestAnimationFrame(bottom);
    return () => cancelAnimationFrame(frame);
  }, [conversation, pending]);
  function save(j: Result) {
    display(
      (prev) =>
        prev && {
          ...prev,
          turns: prev.turns.map((t) => (t.job?.id === j.id ? { ...t, job: j } : t)),
        },
    );
    inspect((prev) => prev && { ...prev, result: j });
  }
  const composer = (
    <Composer
      {...{
        draft,
        editing: activePlan?.product,
        setDraft: write,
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
      }}
    />
  );
  return (
    <div
      className={"app" + (side ? " with-side" : "") + (preview ? " with-preview" : "")}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes("Files")) {
          e.preventDefault();
          dragging(true);
        }
      }}
      onDragLeave={(e) => {
        if (!e.relatedTarget) dragging(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        dragging(false);
        appendPhotos(e.dataTransfer.files);
      }}
    >
      {side && (
        <>
          <button className="side-overlay" aria-label="关闭菜单" onClick={() => sidebar(false)} />
          <Sidebar
            threads={threads}
            current={conversation?.id}
            open={load}
            remove={confirmDelete}
            create={() => void load("")}
            show={(m) => {
              show(m);
              if (isNarrow()) sidebar(false);
            }}
            toggle={sideToggle}
            disabled={!!pending}
          />
        </>
      )}
      <main>
        <header>
          <div className="inline">
            {!side && (
              <button className="icon" aria-label="展开侧边栏" onClick={sideToggle}>
                <PanelLeft />
              </button>
            )}
            {!side && (
              <button
                className="icon"
                title="新对话"
                aria-label="新对话"
                disabled={!!pending}
                onClick={() => load("")}
              >
                <SquarePen />
              </button>
            )}
            {home ? (
              <strong className="studio-topic">
                {side ? <LayoutGrid /> : <img src="/mark.svg" alt="" />}
                {side ? "创作工作台" : "智绘"}
              </strong>
            ) : (
              <strong className="topic">{title}</strong>
            )}
          </div>
          <div className="inline">
            <MemoryStatus compact={!side} open={() => show("memory")} />
            {(conversation || (home && !side)) && (
              <button
                className="icon"
                aria-label="打开作品库"
                title="作品库"
                onClick={() => show("library")}
              >
                <Images />
              </button>
            )}
          </div>
        </header>
        {home ? (
          <StudioHome
            hasProduct={!!draft.image}
            upload={() => fileRef.current?.click()}
            example={example}
            suggest={suggest}
          >
            {composer}
          </StudioHome>
        ) : (
          <>
            <div
              className="feed"
              ref={feed}
              onScroll={(e) => {
                const el = e.currentTarget;
                scrollable(el.scrollHeight - el.scrollTop - el.clientHeight > 96);
              }}
            >
              <section className="stream">
                {conversation?.turns.map((t) => (
                  <Exchange
                    key={t.seq}
                    turn={t}
                    planCard={
                      t.draft && (
                        <PlanCard
                          original={t.draft}
                          value={edited?.id === t.draft.id ? edited : t.draft}
                          change={(value) => {
                            editPlan(planChanges(t.draft!, value) ? value : null);
                            warn("");
                          }}
                          act={(action) => void actOnPlan(t.draft!, action)}
                          busy={busy || (!!edited && edited.id !== t.draft.id)}
                          saving={saving === t.draft.id}
                        />
                      )
                    }
                    referenced={t.reference && versions.get(t.reference.id)}
                    last={t === last && !pending}
                    preview={inspect}
                    again={() => restore(t)}
                    needsImage={t.attached && !retryImage(t)}
                    suggest={suggest}
                  />
                ))}
                {pending && (
                  <div className="exchange">
                    <div className="user">
                      {pending.image && (
                        <div className="user-file">
                          <LocalPhoto image={pending.image} />
                        </div>
                      )}
                      <p>{pending.text}</p>
                    </div>
                    <div className="author">
                      <img src="/mark.svg" alt="" />
                      智绘 Agent
                    </div>
                    <Progress />
                  </div>
                )}
              </section>
            </div>
            <div className="dock">
              {scrollHint && (
                <button className="icon scroll" onClick={bottom} aria-label="回到最新消息">
                  <ChevronDown />
                </button>
              )}
              {composer}
              <small>请核实商品信息和文案后再发布</small>
            </div>
          </>
        )}
      </main>
      {preview && (
        <PreviewPane
          active={preview}
          close={() => inspect(null)}
          select={(i) => inspect({ ...preview, index: i })}
          save={save}
          reuse={reuse}
        />
      )}
      {modal === "help" && <Guide close={close} tryExample={example} />}
      {modal === "memory" && <MemoryPanel close={close} />}
      {deleting && (
        <DeleteThread thread={deleting} close={() => confirmDelete(null)} removed={removed} />
      )}
      {modal === "find" && <SearchDialog threads={threads} open={load} close={close} />}
      {modal === "library" && <Library threads={threads} open={load} close={close} fail={warn} />}
      {drag && (
        <div className="drag">
          <ImagePlus />
          松开添加商品底图
        </div>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  <MemoryProvider>
    <App />
  </MemoryProvider>,
);
