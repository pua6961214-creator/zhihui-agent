export const styles = {
  garden: "自然光影",
  warm: "暖调影棚",
  cool: "清透冷调",
} as const;
export type Style = keyof typeof styles;
export type Mode = "local" | "model";
export type ModelSelection = {
  chat_model_id: string;
  image_model_id: string;
  search_mode: string;
};
type ModelChoice = { id: string; name: string };
export type ModelCatalog = {
  defaults: ModelSelection;
  chat_models: ModelChoice[];
  image_models: ModelChoice[];
  search_modes: ModelChoice[];
};
export type Brief = {
  name: string;
  selling_points: string;
  style: Style;
  mode: Mode;
};
export type Text = { headline: string; subtitle: string };
export type Shot = {
  kind: "scene" | "white" | "feature" | "detail";
  label: string;
  text: Text | null;
};
export type Study = {
  art?: {
    source: "vision" | "local" | "fallback" | "reviewed";
    advice: { reference: number };
  } | null;
  status: "ready" | "unknown" | "empty" | "unavailable";
  message: string;
  category: string;
  candidates: number;
  visual_ranked: boolean;
  ocr: boolean;
  composition: string;
  visual: string;
  writing: string;
  platforms?: {
    platform: string;
    status: "ready" | "partial" | "empty" | "unavailable";
    candidates: number;
    message: string;
    query?: string;
    compared?: number;
    rejected?: number;
    encoder?: string;
    ingestion?: {
      mysql?: number;
      subject: number;
      design: number;
      duplicate: number;
      filtered: number;
      failed: number;
      pending: number;
    } | null;
  }[];
  samples: {
    role?: string;
    library?: "subject" | "design" | null;
    similarity?: number | null;
    design_quality?: number | null;
    demo?: boolean;
    store: string;
    url: string;
    title: string;
    position: string;
    span: number;
    tone: string;
    color: string;
    writing: string;
    copy_source: string;
    ocr_lines: number;
  }[];
};
export type Stage = {
  pattern: "arch" | "rays" | "folds" | "orbit" | "lattice" | "ripple" | "wave" | "terrace";
  surface: "paper" | "stone" | "oak" | "glass" | "satin";
  palette: "amber" | "jade" | "lagoon" | "rose" | "cobalt" | "oat" | "citrus";
  angle: number;
  horizon: number;
  layers: number;
};
export type Plan = {
  marketing?: {
    cue: string;
    research?: {
      binding: string;
      facts: string[];
      conflicts: string[];
      sources: {
        source_id: string;
        automatic?: boolean;
        page: string;
        scope: "本品" | "同类";
        kind: "规格" | "详情" | "评价";
        topic: string;
        terms: string[];
        concern: string;
        specs: string[];
        sentiment: "positive" | "negative" | "neutral" | "mixed" | null;
      }[];
      angle: string;
      basis: string;
      concern: string;
      motive: string;
      note: string;
    } | null;
    draft_checks?: Record<string, number>;
    selling?: {
      reviewer?: string;
      edits?: Record<string, string>;
      preference?: Record<string, number>;
      facts: string[];
      primary: string;
      audience: string;
      concern: string;
      motive: string;
      compared: number;
      shared: number;
      references: { id: string; brand: string; page: string; move: string }[];
      voices: {
        voice: string;
        text: { headline: string; subtitle: string };
        scores: Record<string, number>;
      }[];
      choice: string;
      note: string;
    } | null;
    evidence: Partial<Record<Shot["kind"], string>>;
    editorial?: {
      anchors?: Partial<Record<Shot["kind"], string>>;
      combinations: number;
      rejected: number;
      protected: Shot["kind"][];
      selected: Partial<Record<Shot["kind"], string>>;
      reasons: string[];
    } | null;
  } | null;
  production?: {
    director?: {
      tone: string;
      origin: string;
      palette: Stage["palette"];
      color: string;
      fraction: number;
      evidence: Record<string, string>;
      priorities: Partial<Record<Shot["kind"], string>>;
      selection: string;
      summary: string;
      revised: boolean;
      options: {
        name: string;
        score: number;
        layouts: string[];
        reasons: string[];
      }[];
    } | null;
    strategy: "auto" | "studio" | "graphic" | "editorial";
    screening: string;
    steps: { tool: string; role: string; result: string }[];
    rejected: Record<string, number>;
    edition?: number;
    takes?: {
      label: string;
      box: number[];
      use: "pack" | "macro" | "whole" | "print" | "view";
      rim?: { box: number[] } | null;
    }[];
    shoot?: {
      focal: number;
      horizon: number;
      key: "left" | "right";
      modifier: "window" | "strip" | "diffuse";
    } | null;
    judge?: string;
    ad_judge?: string;
    candidates: Record<
      string,
      {
        title: string;
        score: number;
        metrics: Record<string, number>;
        font_name?: string;
        layout_score?: number | null;
        aesthetic?: number | null;
        ad_score?: number | null;
      }[]
    >;
  } | null;
  execution?: {
    planning?: { code: string; detail: string; nodes: string[] }[];
    agents?: Record<
      string,
      {
        steps: number;
        requests: number;
        tokens: number;
        images: number;
        failures: number;
        limits: {
          steps: number;
          requests: number;
          tokens: number;
          images: number;
        };
      }
    >;
    delegations?: {
      agent: string;
      tool: string;
      shot: string;
      status: "done" | "empty" | "repair" | "failed";
      policy?: "legacy" | "local" | "model" | "fallback";
      variant?: string;
      probe?: string;
      turn?: number;
      count: number;
      elapsed_ms: number;
    }[];
    trace_id?: string;
    confirmed_tokens?: number;
    cost_cny?: string | null;
    unpriced?: number;
    calls?: {
      operation: string;
      agent?: string;
      elapsed_ms: number;
      error: string;
      http_status?: number | null;
      total_tokens?: number | null;
      images: number;
      cost_cny?: string | null;
    }[];
    requests: number;
    images: number;
    tokens: number;
    estimated: number;
    failures: number;
    blocked: string[];
    limits: { requests: number; images: number; tokens: number };
  } | null;
  materials?: {
    role: ExtraRole;
    accepted: boolean;
    note: string;
    similarity?: number | null;
  }[];
  creative?: {
    evidence?: Record<
      string,
      {
        id: string;
        title: string;
        guidance: string;
        version: string;
        cosine?: number | null;
        bm25?: number | null;
        fallback?: string;
        encoder?: string;
      }[]
    >;
    source: "vision" | "local" | "fallback";
    story: {
      recovered_roles?: string[];
      scene: {
        setting: "prism" | "silk" | "linen" | "sunlit" | "botanical" | "comic";
        stage?: Stage | null;
      };
      family: "snack" | "beauty" | "living" | "digital" | "general";
      prop: "plate" | "boat" | "plinth" | "none";
    };
    options: Record<
      string,
      {
        setting: "prism" | "silk" | "linen" | "sunlit" | "botanical" | "comic";
        stage?: Stage | null;
        sampled_light?: boolean;
        treatment?: {
          composition?: {
            rim_ids?: number[];
            serving?: "none" | "plate" | "boat";
            flow?: string | null;
            angle: number;
            windows: number[][];
          } | null;
        } | null;
        photo?: boolean;
        title?: string;
        anchor: "left" | "center" | "right";
        score: number;
      }[]
    >;
  } | null;
  campaign?: "snack" | null;
  review?: {
    status: "passed" | "manual" | "edited" | "disabled";
    summary: string;
    changes: string[];
  } | null;
  checks?: Partial<
    Record<
      Shot["kind"],
      {
        coverage: number;
        take_ids?: number[];
        long_edge: number;
        fusion?: {
          table?: {
            material: "glaze" | "paper";
            modifier: "strip" | "window" | "diffuse";
            ambient: [number, number, number];
            count: number;
            tiers: number;
            contact: number;
            reflection: number;
            backlit: boolean;
          } | null;
          projection?: string;
          key: "left" | "right";
          surface: string;
          props: string[];
          elevation: number;
          contact_pixels: number;
          reflection: number;
        } | null;
        attempts: number;
        source_match: boolean;
        crop: boolean;
      }
    >
  >;
  references?: Study | null;
  brief: Brief;
  background: string;
  shots: Shot[];
  profile: {
    name: string;
    category: string;
    color: string;
    source: string;
    method: string;
    warnings: string[];
    original_size: number[];
  };
};
export type Job = {
  id: string;
  created: number;
  state: "queued" | "running" | "done" | "failed";
  message: string;
  progress: number;
  plan: Plan | null;
  version: number;
};
export type Result = Job & { plan: Plan };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch("/api/" + path, init);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new ApiError(
      typeof error.detail === "string" ? error.detail : "请求未完成，请检查输入或本地服务。",
      response.status,
    );
  }
  return response.json();
}
export function file(job: Job, shot: Shot, small = false) {
  return (
    "/api/jobs/" +
    job.id +
    "/files/" +
    shot.kind +
    (small ? "-small" : "") +
    ".jpg?v=" +
    job.version
  );
}
export function errorMessage(error: unknown) {
  return error instanceof TypeError
    ? "无法连接本地服务，请检查启动窗口。"
    : error instanceof Error
      ? error.message
      : "请稍后重试。";
}

export type Thread = {
  id: string;
  has_draft?: boolean;
  title: string;
  created: number;
  product: string;
  jobs: string[];
  running: boolean;
};
export type ToolEvent = {
  seq: number;
  type: "TOOL_CALL_START" | "TOOL_CALL_RESULT" | "TOOL_CALL_PROGRESS";
  call_id: string;
  name: string;
  label: string;
  detail?: string;
  status?: "done" | "warning" | "failed";
  elapsed_ms?: number;
  progress?: number;
};
export type RunEvent =
  | ToolEvent
  | {
      seq: number;
      type: "RUN_STARTED" | "QUEUE_STATE" | "RUN_ERROR" | "RUN_FINISHED";
      detail?: string;
      call_id?: never;
    };
export type Run = {
  memory?: { sources: string[]; choices: string };
  execution?: Plan["execution"];
  selection?: { chat: string; image: string; search: string };
  id: string;
  state: "running" | "done" | "failed";
  events: RunEvent[];
  report?: Study | null;
};
export type Turn = {
  draft?: DesignDraft;
  run?: Run;
  seq: number;
  attached: boolean;
  preview_url?: string;
  prompt: string;
  model: string;
  answer: string;
  job: Job | null;
  created: number;
  reference?: { id: string; kind: Shot["kind"] };
};
export type DraftShot = Pick<Shot, "kind" | "label"> &
  Text & {
    hidden: boolean;
    anchor: "auto" | "left" | "center" | "right";
    placement: "left" | "center" | "right";
  };
export type DesignDraft = {
  id: string;
  version: number;
  expires: number;
  task: string | null;
  product: string;
  style: Style;
  shots: DraftShot[];
  preview_url: string;
  enhanced: boolean;
  image_name: string;
  online_image: boolean;
  plate_ready: boolean;
  problem: string;
  last_edit: string;
};
export type Conversation = { id: string; turns: Turn[] };
export const extraRoles = ["loose", "detail", "side", "back"] as const;
export type ExtraRole = (typeof extraRoles)[number];
export const roleNames = {
  loose: "散装实拍",
  detail: "细节图",
  side: "侧面实拍",
  back: "背面实拍",
};
export type Draft = {
  creation?: "preview" | "instant";
  enhanced?: boolean;
  master?: File;
  text: string;
  viewSet?: { id: string; roles: ExtraRole[] };
  image: File | null;
  style?: Style;
} & Partial<Record<ExtraRole, File>>;
export const blank: Draft = { text: "", image: null };
export const archiveURL = (id: string) => "/api/jobs/" + id + "/download";
export const cutoutURL = (id: string) => "/api/jobs/" + id + "/files/cutout.png";
export const unfinished = (j: Job | null) => j?.state === "queued" || j?.state === "running";
export const displayedDate = (time: number) =>
  new Date(time * 1000).toLocaleDateString("zh-CN", {
    month: "short",
    day: "numeric",
  });
