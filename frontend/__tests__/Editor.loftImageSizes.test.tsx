/**
 * SPEC-ADDON-214 / SPEC-CORE-215 I8: knowledge's `Editor`, in the file-detail
 * slot, waits for its loft image sizes on the load that opens a `.md` file, as
 * the core's Markdown file page does: at most 800 ms, only for ids whose size
 * is not yet known, behind its loading card, in every view mode. A plain-text
 * document and a view-mode change after loading do not wait.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useMemo, useState, type ReactElement } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { ShortcutsProvider } from "@/components/ShortcutsProvider";
import { dirtyRegistry } from "@/lib/dirtyRegistry";
import {
  MarkdownChromeProvider,
  type MarkdownViewMode,
} from "@/lib/markdownChromeContext";
import { _resetPolicyCache } from "@/hooks/usePolicy";
import { editorContent, setEditorContent } from "./editorTestDriver";

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(""),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/drive/d",
}));

if (!Range.prototype.getClientRects) {
  Range.prototype.getClientRects = () =>
    ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as unknown as DOMRectList;
}
if (!Range.prototype.getBoundingClientRect) {
  Range.prototype.getBoundingClientRect = () => new DOMRect();
}

const KnowledgeEditSection = (await import("../KnowledgeEditSection")).default;

const LOADING = "Loading...";

let counter = 0;
function freshId(tag: string): string {
  return `${tag}${String(++counter).padStart(12 - tag.length, "0")}`;
}

const loft = (id: string) => `![${id}](loft://${id})`;

interface BatchCall {
  ids: string[];
  resolve: (files: Array<Record<string, unknown>>) => void;
  fail: () => void;
}

interface Doc {
  body: string;
  mime: string;
  filename: string;
}

let batches: BatchCall[] = [];
let streams: string[] = [];
let docs: Record<string, Doc> = {};

function idsOf(body: unknown): string[] {
  if (typeof body !== "string") return [];
  const parsed = JSON.parse(body) as unknown;
  if (Array.isArray(parsed)) return parsed as string[];
  for (const value of Object.values(parsed as Record<string, unknown>)) {
    if (Array.isArray(value)) return value as string[];
  }
  return [];
}

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "content-type": "application/json" },
  });

function note(body: string): string {
  const id = freshId("note");
  docs[id] = { body, mime: "text/markdown", filename: `${id}.md` };
  return id;
}

beforeEach(() => {
  batches = [];
  streams = [];
  docs = {};
  dirtyRegistry.reset();
  _resetPolicyCache();
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes("/api/files/batch/get")) {
        return new Promise<Response>((resolve) => {
          batches.push({
            ids: idsOf(init?.body),
            resolve: (files) => resolve(json(files)),
            fail: () => resolve(json({ detail: "down" }, 500)),
          });
        });
      }
      if (url.includes("/addon-policies")) {
        return Promise.resolve(json({ addons: { knowledge: { default: true, features: { editor: true } } } }));
      }
      if (url.includes("/wiki-resolutions")) return Promise.resolve(json({ resolutions: {} }));
      const stream = url.match(/\/api\/files\/([^/?]+)\/stream/);
      if (stream && docs[stream[1]]) {
        streams.push(stream[1]);
        return Promise.resolve(
          new Response(docs[stream[1]].body, { status: 200, headers: { etag: '"e1"' } }),
        );
      }
      const meta = url.match(/\/api\/files\/([^/?]+)$/);
      if (meta && docs[meta[1]] && (init?.method ?? "GET") === "GET") {
        const doc = docs[meta[1]];
        return Promise.resolve(json({ id: meta[1], mime_type: doc.mime, filename: doc.filename, folder_path: "" }));
      }
      return Promise.resolve(json({ detail: "not in the case" }, 404));
    }),
  );
});

afterEach(() => {
  cleanup();
  dirtyRegistry.reset();
  vi.unstubAllGlobals();
});

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function Host({ fileId, mode, plain }: { fileId: string; mode: MarkdownViewMode; plain?: boolean }): ReactElement {
  const [viewMode, setViewMode] = useState<MarkdownViewMode>(mode);
  const [lastMode, setLastMode] = useState(mode);
  if (mode !== lastMode) {
    setLastMode(mode);
    setViewMode(mode);
  }
  const value = useMemo(
    () => ({ viewMode, setViewMode, publishSaveState: () => undefined, isMobile: false }),
    [viewMode],
  );
  return (
    <ShortcutsProvider>
      <MarkdownChromeProvider value={value}>
        <button type="button" onClick={() => setViewMode("edit")}>
          host-edit
        </button>
        <button type="button" onClick={() => setViewMode("preview")}>
          host-preview
        </button>
        <KnowledgeEditSection fileId={fileId} drive="d" plainTextDocument={plain} />
      </MarkdownChromeProvider>
    </ShortcutsProvider>
  );
}

function previewImg(container: HTMLElement, id: string): HTMLImageElement | null {
  return container.querySelector<HTMLImageElement>(`.markdown-body img[src*="/api/files/${id}/"]`);
}

const editArea = () => screen.queryByLabelText("Markdown editor");

/** Anything of the note's body on screen: its preview or its editor. */
function bodyShown(container: HTMLElement, marker: string): boolean {
  const preview = [...container.querySelectorAll(".markdown-body")].some((el) =>
    (el.textContent ?? "").includes(marker),
  );
  const editor = editArea();
  return preview || (editor !== null && editorContent(editor).includes(marker));
}

/** Teaches the tab the size of `id` through a note opened and answered beforehand. */
async function learnSize(id: string, width: number, height: number): Promise<void> {
  const page = note(loft(id));
  const view = render(<Host fileId={page} mode="preview" />);
  await waitFor(() => expect(batches.some((c) => c.ids.includes(id))).toBe(true));
  batches.find((c) => c.ids.includes(id))!.resolve([{ id, image_width: width, image_height: height }]);
  await waitFor(() => expect(previewImg(view.container, id)?.getAttribute("width")).toBe(String(width)));
  view.unmount();
}

describe("SPEC-CORE-215 I8 knowledge's Editor waits for loft image sizes on a file-open load", () => {
  for (const mode of ["preview", "split", "edit"] as const) {
    it(`in ${mode}: keeps the loading card while the lookup is out, then draws the body with each image at its stored size`, async () => {
      const image = freshId("imag");
      const page = note(`# Title\n\n${loft(image)}\n\nMARK-AFTER the picture.`);

      const { container } = render(<Host fileId={page} mode={mode} />);

      await waitFor(() => expect(batches).toHaveLength(1));
      expect(batches[0].ids).toEqual([image]);
      await sleep(300);
      expect(screen.getByText(LOADING)).toBeInTheDocument();
      expect(bodyShown(container, "MARK-AFTER")).toBe(false);
      expect(editArea()).toBeNull();

      await act(async () => {
        batches[0].resolve([{ id: image, image_width: 1600, image_height: 900 }]);
      });

      await waitFor(() => expect(previewImg(container, image)).not.toBeNull());
      expect(previewImg(container, image)!.getAttribute("width")).toBe("1600");
      expect(previewImg(container, image)!.getAttribute("height")).toBe("900");
      await waitFor(() => expect(editArea()).not.toBeNull());
      expect(editorContent(editArea()!)).toContain("MARK-AFTER");
    });
  }

  it("draws the body unsized 800 ms after its fetch when the lookup has not answered, and a late answer sizes the image already drawn", async () => {
    const image = freshId("imag");
    const page = note(`${loft(image)}\n\nMARK-LATE`);

    const { container } = render(<Host fileId={page} mode="preview" />);
    await waitFor(() => expect(batches).toHaveLength(1));
    const fetchedAt = performance.now();

    await sleep(600);
    expect(bodyShown(container, "MARK-LATE")).toBe(false);
    await waitFor(() => expect(bodyShown(container, "MARK-LATE")).toBe(true), { timeout: 1500 });
    expect(performance.now() - fetchedAt).toBeLessThan(1100);
    const img = previewImg(container, image)!;
    expect(img.getAttribute("width")).toBeNull();

    await act(async () => {
      batches[0].resolve([{ id: image, image_width: 400, image_height: 300 }]);
    });
    await waitFor(() => expect(img.getAttribute("width")).toBe("400"));
    expect(previewImg(container, image)).toBe(img);
  });

  it("draws the body at once, unsized, when the lookup fails", async () => {
    const image = freshId("imag");
    const page = note(`${loft(image)}\n\nMARK-FAIL`);

    const { container } = render(<Host fileId={page} mode="preview" />);
    await waitFor(() => expect(batches).toHaveLength(1));
    expect(bodyShown(container, "MARK-FAIL")).toBe(false);
    const failedAt = performance.now();

    await act(async () => {
      batches[0].fail();
    });
    await waitFor(() => expect(bodyShown(container, "MARK-FAIL")).toBe(true));
    expect(performance.now() - failedAt).toBeLessThan(300);
    expect(previewImg(container, image)!.getAttribute("width")).toBeNull();
  });

  it("sends nothing and waits for nothing when every loft size is known, or the body has no loft image", async () => {
    const image = freshId("imag");
    await learnSize(image, 200, 100);
    const sent = batches.length;

    const known = note(`${loft(image)}\n\nMARK-KNOWN`);
    const plain = note("No pictures here. MARK-NONE");

    const first = render(<Host fileId={known} mode="preview" />);
    await waitFor(() => expect(bodyShown(first.container, "MARK-KNOWN")).toBe(true));
    expect(previewImg(first.container, image)!.getAttribute("width")).toBe("200");
    first.unmount();

    const second = render(<Host fileId={plain} mode="preview" />);
    await waitFor(() => expect(bodyShown(second.container, "MARK-NONE")).toBe(true));

    expect(batches).toHaveLength(sent);
  });

  for (const from of ["edit", "preview"] as const) {
    it(`a file change from a note in ${from} waits for the next note's sizes, then draws it sized`, async () => {
      const first = note("First note. MARK-FIRST");
      const image = freshId("imag");
      const second = note(`${loft(image)}\n\nMARK-SECOND`);

      const view = render(<Host fileId={first} mode={from} />);
      await waitFor(() => expect(bodyShown(view.container, "MARK-FIRST")).toBe(true));

      view.rerender(<Host fileId={second} mode="preview" />);
      await waitFor(() => expect(batches.some((c) => c.ids.includes(image))).toBe(true));
      await sleep(300);
      expect(bodyShown(view.container, "MARK-SECOND")).toBe(false);

      await act(async () => {
        batches.find((c) => c.ids.includes(image))!.resolve([{ id: image, image_width: 640, image_height: 480 }]);
      });
      await waitFor(() => expect(previewImg(view.container, image)).not.toBeNull());
      expect(previewImg(view.container, image)!.getAttribute("width")).toBe("640");
    });
  }

  it("never draws the previous file's body when the file changes during the wait", async () => {
    const image = freshId("imag");
    const first = note(`${loft(image)}\n\nMARK-STALE`);
    const second = note("The next note. MARK-NEXT");

    const view = render(<Host fileId={first} mode="split" />);
    await waitFor(() => expect(batches.some((c) => c.ids.includes(image))).toBe(true));

    const seen: boolean[] = [];
    const observer = new MutationObserver(() => seen.push(bodyShown(view.container, "MARK-STALE")));
    observer.observe(view.container, { childList: true, subtree: true, characterData: true });

    view.rerender(<Host fileId={second} mode="split" />);
    await waitFor(() => expect(bodyShown(view.container, "MARK-NEXT")).toBe(true));
    await act(async () => {
      batches.find((c) => c.ids.includes(image))!.resolve([{ id: image, image_width: 10, image_height: 10 }]);
    });
    await sleep(1000);
    observer.disconnect();

    expect(seen.includes(true)).toBe(false);
    expect(bodyShown(view.container, "MARK-STALE")).toBe(false);
    expect(bodyShown(view.container, "MARK-NEXT")).toBe(true);
  });

  it("draws a plain-text document as soon as it is fetched, whatever batch/get does", async () => {
    const id = freshId("text");
    docs[id] = { body: `${loft(freshId("imag"))}\nMARK-PLAIN`, mime: "text/plain", filename: `${id}.txt` };

    render(<Host fileId={id} mode="edit" plain />);

    const editor = await screen.findByLabelText("Text editor", {}, { timeout: 300 });
    expect(editorContent(editor)).toContain("MARK-PLAIN");
  });

  it("sends no body request and keeps the buffer on a view-mode change after loading", async () => {
    const page = note("Body text. MARK-BUFFER");

    render(<Host fileId={page} mode="edit" />);
    const editor = await screen.findByLabelText("Markdown editor");
    setEditorContent(editor, "Typed but not saved. MARK-TYPED");
    const fetched = streams.length;

    fireEvent.click(screen.getByText("host-preview"));
    await sleep(100);
    fireEvent.click(screen.getByText("host-edit"));
    await sleep(100);

    expect(streams).toHaveLength(fetched);
    expect(editorContent(screen.getByLabelText("Markdown editor"))).toBe("Typed but not saved. MARK-TYPED");
  });
});
