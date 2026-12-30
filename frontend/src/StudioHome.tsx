import { useState, type ReactNode } from "react";
import {
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  Feather,
  ImagePlus,
  Lightbulb,
  Maximize2,
} from "lucide-react";
import { Dialog } from "./Dialog";

const shots = [
  ["scene", "场景海报"],
  ["white", "白底主图"],
  ["feature", "卖点展示"],
  ["detail", "细节特写"],
] as const;
const demo = "/api/jobs/demo/files/";

type Props = {
  children: ReactNode;
  hasProduct: boolean;
  upload: () => void;
  example: () => void;
  suggest: (text: string) => void;
};

export function StudioHome({
  children,
  hasProduct,
  upload,
  example,
  suggest,
}: Props) {
  const [selected, setSelected] = useState<number | null>(null);
  const [demoAvailable, setDemoAvailable] = useState(true);
  const shot = selected === null ? null : shots[selected];

  return (
    <section className="studio-home" aria-label="智绘商品图工作台">
      <div className="studio-page">
        {!hasProduct && (
          <div className="studio-hero">
            <div className="studio-intro">
              <h1>
                智绘
                <svg viewBox="0 0 36 33" fill="currentColor" aria-hidden="true">
                  <path d="M13 6C14 15 17 18 26 19C17 20 14 23 13 32C12 23 9 20 0 19C9 18 12 15 13 6Z" />
                  <path d="M28 0Q29 7 36 8Q29 9 28 16Q27 9 20 8Q27 7 28 0Z" />
                </svg>
              </h1>
              <p>上传一张底图，创作一套商品图。</p>
              <div className="studio-actions">
                <button className="studio-upload" onClick={upload}>
                  <ImagePlus />
                  上传商品图
                </button>
                {demoAvailable && (
                  <button className="studio-try" onClick={example}>
                    试用耳机示例
                    <ArrowUpRight />
                  </button>
                )}
              </div>
            </div>
            {demoAvailable && (
              <div className="studio-display" aria-hidden="true">
                <div className="studio-orbit" />
                <div className="studio-plinth" />
                <img
                  src={demo + "cutout.png"}
                  alt=""
                  onError={() => setDemoAvailable(false)}
                />
              </div>
            )}
          </div>
        )}
        {children}
        {!hasProduct && (
          <div className="studio-prompts">
            <button
              onClick={() =>
                suggest("能推荐一套适合我商品的拍摄风格和构图方案吗？")
              }
            >
              <Lightbulb />
              构思套图方案
            </button>
            <button onClick={() => suggest("帮我想几个适合商品海报的标题")}>
              <Feather />
              找文案灵感
            </button>
          </div>
        )}
        {demoAvailable && !hasProduct && (
          <section className="studio-gallery" aria-label="耳机套图示例">
            <div className="row">
              <h2>套图示例</h2>
              <span>4 张 · 1600 × 1600 px</span>
            </div>
            <div className="studio-shots">
              {shots.map(([kind, label], index) => (
                <button
                  key={kind}
                  onClick={() => setSelected(index)}
                  aria-label={"预览" + label}
                >
                  <span className="studio-thumb">
                    <img src={demo + kind + "-small.jpg"} alt="" />
                    <Maximize2 />
                  </span>
                  {label}
                </button>
              ))}
            </div>
          </section>
        )}
        {shot && selected !== null && (
          <Dialog title={shot[1]} close={() => setSelected(null)}>
            <img
              className="studio-full"
              src={demo + shot[0] + ".jpg"}
              alt={shot[1]}
            />
            <div className="studio-gallery-nav">
              <button
                className="icon"
                aria-label="上一张"
                onClick={() =>
                  setSelected((selected + shots.length - 1) % shots.length)
                }
              >
                <ChevronLeft />
              </button>
              <span aria-live="polite">
                {selected + 1} / {shots.length}
              </span>
              <button
                className="icon"
                aria-label="下一张"
                onClick={() => setSelected((selected + 1) % shots.length)}
              >
                <ChevronRight />
              </button>
            </div>
            <button
              className="studio-upload"
              onClick={() => {
                setSelected(null);
                example();
              }}
            >
              用这款耳机试做
              <ArrowUpRight />
            </button>
          </Dialog>
        )}
      </div>
    </section>
  );
}
