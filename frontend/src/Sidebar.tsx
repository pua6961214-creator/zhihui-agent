import { useEffect, useState } from "react";
import {
  SquarePen,
  Search,
  Images,
  PanelLeft,
  MessageSquare,
  LoaderCircle,
  ChevronRight,
  CircleHelp,
  Trash2,
  BookHeart,
} from "lucide-react";
import { type Thread, api, type Result, file, displayedDate, errorMessage } from "./api";
import { Dialog } from "./Dialog";

export type Modal = "find" | "library" | "help" | "memory" | null;
const modifier = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";
export function Sidebar({
  threads,
  current,
  open,
  remove,
  show,
  create,
  toggle,
  disabled,
}: {
  threads: Thread[];
  current?: string;
  open: (id: string) => void;
  remove: (t: Thread) => void;
  show: (m: Modal) => void;
  create: () => void;
  toggle: () => void;
  disabled: boolean;
}) {
  return (
    <aside className="sidebar">
      <div className="side-top row">
        <div className="brand">
          <img src="/mark.svg" alt="" />
          智绘
        </div>
        <button className="icon" title="收起侧边栏" aria-label="收起侧边栏" onClick={toggle}>
          <PanelLeft />
        </button>
      </div>
      <nav>
        <button className="new" disabled={disabled} onClick={create}>
          <SquarePen />
          新对话<kbd>{modifier} ⇧ O</kbd>
        </button>
        <button onClick={() => show("find")} disabled={disabled}>
          <Search />
          搜索对话<kbd>{modifier} K</kbd>
        </button>
        <button onClick={() => show("library")} disabled={disabled}>
          <Images />
          作品库
        </button>
        <button onClick={() => show("memory")} disabled={disabled}>
          <BookHeart />
          设计记忆
        </button>
      </nav>
      <div className="recent">
        <h3>最近对话</h3>
        {threads.length ? (
          threads.map((t) => (
            <div key={t.id} className={"thread-row" + (t.id === current ? " active" : "")}>
              <button
                className="thread-open"
                disabled={disabled}
                title={t.title}
                aria-current={t.id === current ? "page" : undefined}
                onClick={() => open(t.id)}
              >
                {t.running ? <LoaderCircle className="spin" /> : <MessageSquare />}
                <span>{t.title}</span>
                {t.has_draft && !t.running && <small className="thread-draft">待确认</small>}
              </button>
              <button
                className="thread-delete"
                aria-label={"删除对话 " + t.title}
                title={t.running ? "任务结束后可删除" : "删除对话"}
                disabled={disabled || t.running}
                onClick={() => remove(t)}
              >
                <Trash2 />
              </button>
            </div>
          ))
        ) : (
          <small>发送消息后会保存在这里</small>
        )}
      </div>
      <div className="bottom-tools">
        <button onClick={() => show("help")}>
          <CircleHelp />
          使用指南
        </button>
      </div>
    </aside>
  );
}
export function DeleteThread({
  thread,
  close,
  removed,
}: {
  thread: Thread;
  close: () => void;
  removed: (id: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function confirm() {
    setBusy(true);
    setError("");
    try {
      await api("threads/" + thread.id, { method: "DELETE" });
      removed(thread.id);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }
  return (
    <Dialog title="删除这条对话？" close={() => !busy && close()}>
      <p className="delete-title">「{thread.title}」</p>
      <p>对话、未完成的方案、临时素材和工具记录将永久删除。已生成的套图会保留在作品库。</p>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      <div className="delete-actions">
        <button className="mini" disabled={busy} onClick={close}>
          取消
        </button>
        <button className="primary" disabled={busy} onClick={confirm}>
          {busy ? "正在删除…" : "确认删除"}
        </button>
      </div>
    </Dialog>
  );
}
export function Library({
  threads,
  open,
  close,
  fail,
}: {
  threads: Thread[];
  open: (id: string, j?: Result) => void;
  close: () => void;
  fail: (s: string) => void;
}) {
  const [jobs, list] = useState<Result[] | null>(null);
  useEffect(() => {
    api<Result[]>("jobs")
      .then(list)
      .catch(() => {
        fail("无法读取作品库");
        close();
      });
  }, []);
  return (
    <Dialog large title="作品库" close={close}>
      {!jobs?.length ? (
        <p>{jobs ? "还没有作品，发送一张底图试试。" : "正在加载…"}</p>
      ) : (
        <div className="library">
          {jobs.map((j) => (
            <button
              key={j.id}
              onClick={() => open(threads.find((t) => t.jobs.includes(j.id))?.id || "", j)}
            >
              <img src={file(j, j.plan.shots[0], true)} alt="" />
              <b>{j.plan.profile.name}</b>
              <small>
                {displayedDate(j.created)} · {j.plan.background}
              </small>
            </button>
          ))}
        </div>
      )}
    </Dialog>
  );
}
export function SearchDialog({
  threads,
  open,
  close,
}: {
  threads: Thread[];
  open: (id: string) => void;
  close: () => void;
}) {
  const [q, query] = useState("");
  const items = threads.filter((t) =>
    (t.title + t.product).toLowerCase().includes(q.toLowerCase().trim()),
  );
  return (
    <Dialog title="搜索对话" close={close}>
      <input
        autoFocus
        type="search"
        placeholder="搜索对话标题或商品名"
        value={q}
        onChange={(e) => query(e.target.value)}
      />
      <div className="matches">
        {items.length ? (
          items.map((t) => (
            <button key={t.id} onClick={() => open(t.id)}>
              <MessageSquare />
              <span>{t.title}</span>
              <small>{displayedDate(t.created)}</small>
              <ChevronRight />
            </button>
          ))
        ) : (
          <p>没有匹配的对话</p>
        )}
      </div>
    </Dialog>
  );
}
export function Guide({ close, tryExample }: { close: () => void; tryExample: () => void }) {
  return (
    <Dialog title="和智绘一起创作" close={close}>
      <h3>一张底图开始</h3>
      <p>
        上传一张底图就能设计四张图。也可以依次上传底图、散装、细节、侧面和背面，点击附图旁的名称调整用途。侧面、背面请用同款实拍，保留完整轮廓，使用纯色或透明背景。支持
        JPG、PNG、WebP，每张最多 16 MB，合计最多 32 MB。
      </p>
      <p>
        散装食品请用透明或纯色背景，颗粒之间留出空隙。无法核实时保留原包装。展开「查看选图依据」可了解附图是否入选、每张宣传图用了什么构图。
      </p>
      <h3>先看方案或一键出图</h3>
      <p>
        默认先看方案。点选场景海报、卖点展示或细节特写，调整文案和主体位置。也可以说“整套换成暖调，细节图去掉文字”。白底图始终无字。确认前不会开始制作成品。
      </p>
      <p>
        方案默认保留 7
        天，实际期限见卡片。保存修改后重新计时。下次打开带有“待确认”的对话就能继续。选择“一键出图”会跳过确认，直接制作。
      </p>
      <h3>选择模型和检索范围</h3>
      <p>
        对话模型理解需求、调度工具，生图模型负责场景背景。两项可以分别切换。在线服务可能接收近期对话、商品、参考图及含附图的成品缩略图。
      </p>
      <p>
        新建套图默认在本地策划。开启“在线增强”后，策划可用所选在线服务，自动检索会在本地参考不足时联网补充。允许保存的平台素材会进入双库，本轮可说“不要入库”。
      </p>
      <p>
        完全离线时，请选「本地助手」和「本地合成」，检索选「仅本地双库」或「关闭检索」。仅限制检索来源时，所选在线模型仍会运行。
      </p>
      <h3>查看工具调用</h3>
      <p>
        发送图片后，可以展开消息里的步骤查看识别、搜索、分析和制图进度。说“只分析同类参考图，先别出图”可以先看报告。刷新页面会接着显示本轮进度。
      </p>
      <h3>跨对话沿用设计</h3>
      <p>
        打开「设计记忆」保存偏好或选择品牌。也可以单独发送“记住，以后用暖色调，主体靠右，大标题”。品牌启用时会更新该品牌。新对话上传底图会沿用设计，说“这次忽略记忆”可临时跳过。
      </p>
      <p>
        在套图下点「设为佳作」可供同类商品参考。「需要调整」会记住你希望改变的部分。删除对话会保留作品和评价，反馈可在设计记忆里撤销。
      </p>
      <h3>在对话中补充要求</h3>
      <p>
        例如“商品名是蓝色马克杯，卖点是弧形手柄，做一套暖色调的图”。每次制作场景海报、白底主图、卖点展示和细节特写。
      </p>
      <h3>接着修改</h3>
      <p>
        试试“把第三张标题改成「日常好物」”或“换成清透冷调”。对话修改会生成新版本。打开图片可直接编辑当前版本、下载或复用商品主体。
      </p>
      <p>Enter 发送，Shift + Enter 换行。请核实商品信息与成图文案。</p>
      <button className="primary" onClick={tryExample}>
        试用示例商品
      </button>
    </Dialog>
  );
}
