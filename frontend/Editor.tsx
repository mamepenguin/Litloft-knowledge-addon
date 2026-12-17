"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import matter from "gray-matter";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Loader2,
  Trash2,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { MarkdownPreview } from "@/components/MarkdownPreview";
import {
  loftImageIdsInMarkdown,
  waitForLoftImageSizes,
} from "@/lib/loftImageSizes";
import { TextLines } from "@/components/TextLines";
import type { DocumentCaptureController } from "@/lib/documentCapture";
import { useToast } from "@/components/ToastProvider";
import { MarkdownViewModeToggle } from "@/components/MarkdownViewModeToggle";
import { PropertiesPanel } from "@/components/PropertiesPanel";
import { markdownContentRegistry } from "@/lib/markdownContentRegistry";
import {
  useMarkdownChrome,
  type MarkdownSaveState,
} from "@/lib/markdownChromeContext";
import { useDirty } from "@/hooks/useDirty";
import { useShortcuts } from "@/hooks/useShortcuts";
import {
  ConflictError,
  encodePlainText,
  getFileContent,
  getFileVersion,
  getPlainTextFile,
  normalisePlainText,
  putFileContent,
  renameFile,
  type PlainTextBlock,
  type PlainTextForm,
} from "./api";
import {
  completeUpload,
  getWikiResolutions,
  initUpload,
  uploadChunk,
  type WikiResolveResult,
} from "@/lib/api";
import EditorToolbar, {
  applyEditorAction,
  type EditorAction,
} from "./EditorToolbar";
import FileLinkModal from "./FileLinkModal";
import MarkdownEditor, {
  type MarkdownEditorHandle,
} from "./MarkdownEditor";
import {
  WikiLinkAutocomplete,
  type WikiLinkAutocompleteHandle,
  type WikiLinkSelection,
} from "./WikiLinkAutocomplete";
import VersionHistoryPanel from "./VersionHistoryPanel";
import { requestVersionHistory } from "./versionHistoryChannel";
import type {
  EditorFlushResult,
  EditorSaveHandle,
} from "./editorSaveHandle";

interface Props {
  fileId: string;
  /**
   * Display name shown in the rename field. Optional in inline mode
   * (the host already shows the title in its own h1) — when omitted,
   * the editor fetches it lazily from ``/api/files/{id}`` so a
   * caller that only knows the id (the file-detail slot) doesn't
   * need to plumb metadata through.
   */
  filename?: string;
  /**
   * The drive this note lives on. Needed for drive-scoped tag
   * autocomplete in the preview pane's Properties Panel. Knowledge
   * notes are always ``.md`` so ``mime_type`` is implied and does
   * not need to be plumbed.
   */
  drive: string;
  /**
   * Optional in inline mode (no back button is rendered there); the
   * Knowledge ``Page.tsx`` host still passes a real handler.
   */
  onBack?: () => void;
  onRenamed?: (newFilename: string) => void;
  onDelete?: () => void;
  /**
   * Phase 2 of the right-pane equivalence spec
   * (docs/superpowers/specs/2026-05-09-right-pane-full-detail.md
   * §4.2.2). When the editor mounts inside the 2-pane right pane via
   * ``KnowledgeEditSection``, the surrounding ``FileDetailContent``
   * already provides the title, breadcrumb, delete affordance and
   * sidebar — re-rendering them here would compete for the same
   * space. ``inlineMode`` strips those bits and lets the editor body
   * (toolbar + editor/preview) sit flush inside the slot.
   *
   * Also publishes dirty state into ``dirtyRegistry`` (always; the
   * registry is harmless when nothing reads it). The Knowledge
   * ``Page.tsx`` host doesn't currently subscribe but it will once
   * the Phase 2.2 navigation guard ships.
   */
  inlineMode?: boolean;
  /**
   * Phase 2 PR-3 (case P): when ``KnowledgeEditSection`` mounts the
   * editor in response to ``?file={id}&edit=1`` (the canonical URL
   * that ``useCreateFile`` now resolves to), focus the editor once
   * the content has loaded so the user lands directly in the edit
   * surface. Re-fires when ``fileId`` changes — navigating between
   * notes with ``?edit=1`` keeps focus on the editor.
   */
  autoFocus?: boolean;
  /**
   * MarkdownDocumentLayout canvas integration: stretch to the full
   * available height instead of the inline-mode 70vh cap. The cap was
   * introduced for the legacy vertical stack so a 5,000-line note
   * wouldn't push other sections off-screen — but in the document
   * layout the canvas IS the editor's home and should fill it
   * (spec 2026-05-10 §3 / E15 fix).
   */
  fillHeight?: boolean;
  /** The host embeds the editor in a pane of its own, so no rule is drawn under the toolbar or above the version history. */
  frameless?: boolean;
  /**
   * The folder_path of this note on the drive. Used when uploading
   * dropped/pasted files so they land in the same folder as the note.
   * When omitted (callers that only pass fileId), the value is fetched
   * lazily from the file metadata API.
   */
  folderPath?: string;
  onDocumentCaptureController?: (
    controller: DocumentCaptureController | null,
  ) => void;
  /**
   * A `.txt` document: edited as plain text, written back in the form it was
   * read in, with none of the Markdown features and no knowledge endpoint.
   */
  plainText?: boolean;
  /** A search term to mark, and scroll to once, the first time Read is shown. */
  highlight?: string;
  /** Lets the host ask whether the editor is dirty and have it save now. */
  saveHandle?: React.MutableRefObject<EditorSaveHandle | null>;
}

/**
 * Why a plain-text document is not written. `held` is a document that was
 * editable until Overwrite found the file no longer is: the viewer's text is
 * kept on screen, read-only.
 */
interface PlainBlock {
  reason: PlainTextBlock;
  held: boolean;
}

interface LoadedBody {
  content: string;
  etag: string;
  form: PlainTextForm | null;
  blocked: PlainTextBlock | null;
}

type SaveState =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "saved"; at: number }
  | { kind: "unchanged" }
  | { kind: "conflict" }
  | { kind: "error"; message: string };

type ViewMode = "edit" | "split" | "preview";

const VIEW_MODE_ROTATION: ViewMode[] = ["edit", "split", "preview"];

const AUTOSAVE_DEBOUNCE_MS = 2000;

// Unique-enough id for upload placeholders. We intentionally avoid
// crypto.randomUUID() because it is only defined in secure contexts
// (HTTPS / localhost); Litloft is served over plain HTTP on the home
// LAN, where crypto.randomUUID is undefined and calling it throws.
// This only needs to be unique among concurrent in-flight uploads, so
// a counter + timestamp + random suffix is sufficient.
let uploadIdCounter = 0;
function nextUploadPlaceholderId(): string {
  uploadIdCounter += 1;
  return `${Date.now()}-${uploadIdCounter}-${Math.random()
    .toString(36)
    .slice(2, 10)}`;
}

export default function Editor({
  fileId,
  filename,
  drive,
  onBack,
  onRenamed,
  onDelete,
  inlineMode,
  fillHeight,
  frameless,
  autoFocus,
  folderPath,
  onDocumentCaptureController,
  plainText = false,
  highlight,
  saveHandle,
}: Props) {
  const t = useTranslations("knowledge.editor");
  const tShortcuts = useTranslations("knowledge.shortcuts");
  const toast = useToast();
  // When mounted under MarkdownDocumentLayout the host owns the
  // unified chrome (view-mode toggle + save dot). The Editor then
  // suppresses its own inline header and reads/writes those bits
  // through the context. Standalone mounts (e.g. the bare /addons/
  // knowledge route) keep their fully local fallback.
  const chrome = useMarkdownChrome();
  const [content, setContent] = useState<string | null>(null);
  const contentRef = useRef<string | null>(null);
  const editorRef = useRef<MarkdownEditorHandle | null>(null);
  const contentRevisionRef = useRef(0);
  const adoptContent = useCallback((next: string | null) => {
    contentRef.current = next;
    contentRevisionRef.current += 1;
    setContent(next);
  }, []);
  const updateContent = useCallback(
    (
      next: React.SetStateAction<string | null>,
      options?: { addToHistory?: boolean },
    ) => {
      const previous = contentRef.current;
      const resolved =
        typeof next === "function" ? next(previous) : next;
      if (resolved === null) {
        adoptContent(null);
        return;
      }
      const editor = editorRef.current;
      if (editor) {
        editor.setContent(resolved, options);
        return;
      }
      contentRevisionRef.current += 1;
      contentRef.current = resolved;
      setContent(resolved);
    },
    [adoptContent],
  );
  const readCurrentContent = useCallback(
    () => editorRef.current?.getContent() ?? contentRef.current,
    [],
  );
  // Phase 4 (spec §D5 / hako sFXCwZDluTPZZkbYuozwJ): track mobile
  // breakpoint so the view-mode toggle can drop the "split" option.
  // Split makes no sense at <768px (editor + preview side-by-side
  // would each be ~half of a 375px viewport). Already implicit in the
  // Knowledge Page.tsx host; centralised here so the inline-mounted
  // Editor in FileDetailContent also gets the right toggle set.
  const [isMobileWidth, setIsMobileWidth] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    return window.innerWidth < 768;
  });
  useEffect(() => {
    function handleResize() {
      setIsMobileWidth(window.innerWidth < 768);
    }
    handleResize();
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);
  // When the host doesn't know the filename (e.g. KnowledgeEditSection
  // only has fileId + drive from the slot props), fetch it ourselves
  // so the rename field and the .md-stripped display name still work.
  const [fetchedFilename, setFetchedFilename] = useState<string | null>(null);
  const [fetchedFolderPath, setFetchedFolderPath] = useState<string | null>(null);
  // Always-current folder path ref for use inside async upload callbacks.
  const folderPathRef = useRef<string>("");
  folderPathRef.current = folderPath ?? fetchedFolderPath ?? "";

  useEffect(() => {
    if (filename !== undefined) return;
    setFetchedFilename(null);
    let cancelled = false;
    fetch(`/api/files/${encodeURIComponent(fileId)}`, {
      credentials: "include",
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((data: { filename?: string; folder_path?: string } | null) => {
        if (!cancelled && data?.filename) setFetchedFilename(data.filename);
        if (!cancelled && data?.folder_path !== undefined)
          setFetchedFolderPath(data.folder_path);
      })
      .catch(() => {
        // Falls through to the empty-string fallback below; rename
        // field is hidden in inlineMode anyway.
      });
    return () => {
      cancelled = true;
    };
  }, [fileId, filename]);
  const effectiveFilename = filename ?? fetchedFilename ?? "";
  const [loadError, setLoadError] = useState<string | null>(null);
  const [plainBlock, setPlainBlockState] = useState<PlainBlock | null>(null);
  const plainBlockRef = useRef<PlainBlock | null>(null);
  const setPlainBlock = useCallback((next: PlainBlock | null) => {
    plainBlockRef.current = next;
    setPlainBlockState(next);
  }, []);
  const plainFormRef = useRef<PlainTextForm>({ bom: false, crlf: false });
  const [saveState, setSaveState] = useState<SaveState>({ kind: "idle" });
  // wiki-link resolutions for the preview pane — fetched on mount and
  // re-fetched after each successful save (so newly-added [[X]] in the
  // body get drawn as clickable links once the backend has indexed
  // them). Optional: fetch failure degrades to all-unresolved spans.
  const [wikiResolution, setWikiResolution] = useState<
    Record<string, WikiResolveResult> | undefined
  >(undefined);
  // When the chrome context is present, the host owns viewMode. Keep
  // a local state for the standalone fallback so this hook stays
  // unconditional (Rules of Hooks).
  const [localViewMode, setLocalViewMode] = useState<ViewMode>("edit");
  const viewMode: ViewMode = chrome ? chrome.viewMode : localViewMode;
  const setViewMode = (m: ViewMode) => {
    if (chrome) chrome.setViewMode(m);
    else setLocalViewMode(m);
  };
  // Snap viewMode out of "split" whenever the viewport drops below
  // the mobile threshold. We prefer "preview" over bouncing back to
  // "edit" — the user was already on a "see the rendered note"
  // intent, so keep them there.
  //
  // Intentionally one-way (Phase 4 review M3, hako 5rtHKXzQd9VJY7WNU5Deg):
  // an iPad rotated portrait → landscape will not return to "split"
  // automatically. We chose not to remember the user's last desktop
  // viewMode separately because the natural usage pattern is "the
  // user picks a mode and stays in it"; auto-restoring "split"
  // after a transient rotation would feel like the toolbar twitched
  // on its own. If a user wants split back they can tap the toggle.
  useEffect(() => {
    if (isMobileWidth && viewMode === "split") {
      setViewMode("preview");
    }
    // setViewMode is a stable identity when ``chrome`` is null, and
    // chrome.setViewMode is stable for the lifetime of the chrome
    // value (memoised in MarkdownDocumentLayout). Excluding it from
    // deps keeps this effect from firing on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isMobileWidth, viewMode]);

  // Publish save lifecycle upward so the host chrome's save dot can
  // reflect the current state. No-op when standalone.
  useEffect(() => {
    if (!chrome) return;
    const next: MarkdownSaveState =
      saveState.kind === "error"
        ? { status: "error", message: saveState.message }
        : {
            status:
              saveState.kind === "unchanged" ? "saved" : saveState.kind,
          };
    chrome.publishSaveState(next);
  }, [chrome, saveState]);
  const etagRef = useRef<string>("");
  const lastSavedRef = useRef<string>("");
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastSaveOutcomeRef = useRef<EditorFlushResult>("failed");
  const fileGenerationRef = useRef({ fileId, generation: 0 });
  if (fileGenerationRef.current.fileId !== fileId) {
    fileGenerationRef.current = {
      fileId,
      generation: fileGenerationRef.current.generation + 1,
    };
  }
  const fileGeneration = fileGenerationRef.current.generation;
  const isCurrentGeneration = useCallback(
    (generation: number) =>
      fileGenerationRef.current.generation === generation,
    [],
  );
  const saveQueueRef = useRef<{
    generation: number;
    tail: Promise<void>;
  }>({ generation: fileGeneration, tail: Promise.resolve() });
  if (saveQueueRef.current.generation !== fileGeneration) {
    saveQueueRef.current = {
      generation: fileGeneration,
      tail: Promise.resolve(),
    };
  }
  const contentFileIdRef = useRef(fileId);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const restoreBusyRef = useRef(false);
  restoreBusyRef.current = restoreBusy;
  const [fileLinkModalOpen, setFileLinkModalOpen] = useState(false);
  const savedSelRef = useRef<{ start: number; end: number } | null>(null);
  // Wiki-link autocomplete state. ``triggerStart`` is the offset
  // immediately AFTER the opening ``[[`` (so substring(triggerStart,
  // caret) gives the query). null = popup closed. Spec 2026-05-12 §3.9.
  const [wikiTrigger, setWikiTrigger] = useState<{
    start: number;
    query: string;
  } | null>(null);
  const wikiAutocompleteRef = useRef<WikiLinkAutocompleteHandle | null>(null);
  // Viewport-space anchor for the autocomplete popup. Recomputed
  // whenever the trigger moves or the editor scrolls / the viewport
  // resizes. ``null`` falls the popup back to legacy in-flow placement.
  const [wikiAnchor, setWikiAnchor] = useState<
    { top: number; left: number; lineHeight: number } | null
  >(null);

  const loadBody = useCallback(async (): Promise<LoadedBody> => {
    if (!plainText) {
      const loaded = await getFileContent(fileId);
      return {
        content: loaded.content,
        etag: loaded.etag,
        form: null,
        blocked: null,
      };
    }
    const loaded = await getPlainTextFile(fileId);
    return {
      content: loaded.text,
      etag: loaded.etag,
      form: loaded.blocked === null ? loaded.form : null,
      blocked: loaded.blocked,
    };
  }, [fileId, plainText]);

  const applyLoaded = useCallback(
    (loaded: LoadedBody, generation: number) => {
      if (!isCurrentGeneration(generation)) return false;
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      etagRef.current = loaded.etag;
      lastSavedRef.current = loaded.content;
      contentFileIdRef.current = fileGenerationRef.current.fileId;
      if (plainText) {
        if (loaded.form) plainFormRef.current = loaded.form;
        setPlainBlock(
          loaded.blocked ? { reason: loaded.blocked, held: false } : null,
        );
      }
      updateContent(loaded.content, { addToHistory: false });
      setSaveState({ kind: "idle" });
      return true;
    },
    [isCurrentGeneration, plainText, setPlainBlock, updateContent],
  );

  const reloadLiveContent = useCallback(
    async (generation: number) => {
      const loaded = await loadBody();
      return applyLoaded(loaded, generation) ? loaded : null;
    },
    [applyLoaded, loadBody],
  );

  const writeBody = useCallback(
    (text: string, ifMatch: string, kind?: "explicit") =>
      putFileContent(
        fileId,
        plainText ? encodePlainText(text, plainFormRef.current) : text,
        ifMatch,
        kind,
      ),
    [fileId, plainText],
  );

  useEffect(() => {
    let cancelled = false;
    restoreBusyRef.current = false;
    setRestoreBusy(false);
    updateContent(null);
    setLoadError(null);
    setPlainBlock(null);
    loadBody()
      .then(async (loaded) => {
        if (cancelled) return;
        if (!plainText) {
          let ids: string[] = [];
          try {
            ids = loftImageIdsInMarkdown(loaded.content);
          } catch {
            // Malformed frontmatter still opens so the editor can report it.
          }
          await waitForLoftImageSizes(ids);
          if (cancelled) return;
        }
        applyLoaded(loaded, fileGeneration);
      })
      .catch((e: Error) => {
        if (!cancelled && isCurrentGeneration(fileGeneration)) {
          setLoadError(e.message);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [
    applyLoaded,
    fileGeneration,
    fileId,
    isCurrentGeneration,
    loadBody,
    setPlainBlock,
    updateContent,
  ]);

  // Fetch wiki-link resolutions whenever the file changes or a save
  // lands — the resolver re-runs against the new on-disk body, so we
  // re-pull to pick up freshly-added [[X]] targets. Errors degrade to
  // undefined (all wiki-links render as unresolved spans).
  //
  // The previous keying on `saveState.kind === "saved" ? at : 0`
  // fetched twice per save: once when transitioning to "saving"
  // (savedAtKey -> 0) and once when transitioning to "saved"
  // (savedAtKey -> at). Bump a counter only on successful save so
  // each save cycle triggers exactly one refetch.
  const [savedRefetchSeq, setSavedRefetchSeq] = useState(0);
  useEffect(() => {
    if (plainText) return;
    let cancelled = false;
    getWikiResolutions(fileId)
      .then((r) => {
        if (!cancelled) setWikiResolution(r);
      })
      .catch(() => {
        if (!cancelled) setWikiResolution(undefined);
      });
    return () => {
      cancelled = true;
    };
  }, [fileId, plainText, savedRefetchSeq]);

  const autoFocusedFileIdRef = useRef<string | null>(null);
  // Depend on the boolean "content has loaded" rather than `content`
  // itself so we don't re-evaluate on every keystroke. The effect only
  // needs to fire once per file load transition; the ref guard handles
  // re-mount idempotency.
  const contentLoaded = content !== null;
  useEffect(() => {
    if (!autoFocus) return;
    if (!contentLoaded) return;
    if (autoFocusedFileIdRef.current === fileId) return;
    const editor = editorRef.current;
    if (!editor) return;
    autoFocusedFileIdRef.current = fileId;
    editor.focus();
  }, [autoFocus, contentLoaded, fileId]);

  const prevViewModeRef = useRef(viewMode);
  useEffect(() => {
    const prev = prevViewModeRef.current;
    prevViewModeRef.current = viewMode;
    if (prev !== "preview" || viewMode === "preview") return;
    const editor = editorRef.current;
    if (!editor) return;
    editor.focus();
    editor.revealSelection();
  }, [viewMode]);

  const enqueueSaveOperation = useCallback(
    <T,>(operation: () => Promise<T>): Promise<T> => {
      const queue = saveQueueRef.current;
      const result = queue.tail.then(operation, operation);
      queue.tail = result.then(
        () => undefined,
        () => undefined,
      );
      return result;
    },
    [],
  );

  const notifySaveSucceeded = useCallback(
    (generation: number) => {
      if (!isCurrentGeneration(generation)) return;
      setSavedRefetchSeq((s) => s + 1);
      if (plainText) return;
      void fetch(
        `/api/addons/knowledge/resync-tags/${encodeURIComponent(fileId)}`,
        { method: "POST", credentials: "include" },
      ).catch(() => {
        // Best-effort; the scanner's hourly pass is the fallback.
      });
      markdownContentRegistry.notifySaved(fileId);
    },
    [fileId, isCurrentGeneration, plainText],
  );

  const performSave = useCallback(
    (text: string, kind?: "explicit") =>
      enqueueSaveOperation(async () => {
        const generation = fileGeneration;
        lastSaveOutcomeRef.current = "failed";
        if (!isCurrentGeneration(generation)) return false;
        if (plainBlockRef.current) return false;
        setSaveState({ kind: "saving" });
        try {
          const result = await writeBody(text, etagRef.current, kind);
          if (!isCurrentGeneration(generation)) return false;
          etagRef.current = result.etag;
          lastSavedRef.current = text;
          lastSaveOutcomeRef.current = "saved";
          if (kind === "explicit" && result.versionAction === "unchanged") {
            setSaveState({ kind: "unchanged" });
          } else {
            setSaveState({ kind: "saved", at: Date.now() });
            notifySaveSucceeded(generation);
          }
          return true;
        } catch (err) {
          if (!isCurrentGeneration(generation)) return false;
          if (err instanceof ConflictError) {
            lastSaveOutcomeRef.current = "conflict";
            setSaveState({ kind: "conflict" });
          } else {
            setSaveState({
              kind: "error",
              message: (err as Error).message,
            });
          }
          return false;
        }
      }),
    [
      enqueueSaveOperation,
      fileGeneration,
      isCurrentGeneration,
      notifySaveSucceeded,
      writeBody,
    ],
  );

  useEffect(() => {
    if (content === null) return;
    if (plainBlock) return;
    if (contentFileIdRef.current !== fileId) return;
    if (restoreBusy) return;
    if (content === lastSavedRef.current) return;
    if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
    saveTimerRef.current = setTimeout(() => {
      const latest = readCurrentContent();
      if (latest !== null) performSave(latest);
    }, AUTOSAVE_DEBOUNCE_MS);
  }, [content, fileId, performSave, plainBlock, readCurrentContent, restoreBusy]);

  const performSaveRef = useRef(performSave);
  performSaveRef.current = performSave;
  const handleReady = content !== null && contentFileIdRef.current === fileId;
  useEffect(() => {
    if (!saveHandle || !handleReady) return;
    const handle: EditorSaveHandle = {
      dirty: () => {
        const latest = readCurrentContent();
        return latest !== null && latest !== lastSavedRef.current;
      },
      flush: async () => {
        if (saveTimerRef.current) {
          clearTimeout(saveTimerRef.current);
          saveTimerRef.current = null;
        }
        // Waits for a save already in flight, so its result is in
        // lastSavedRef before the text is compared.
        await enqueueSaveOperation(async () => undefined);
        for (;;) {
          if (saveTimerRef.current) {
            clearTimeout(saveTimerRef.current);
            saveTimerRef.current = null;
          }
          const latest = readCurrentContent();
          if (latest === null || latest === lastSavedRef.current) {
            return "saved";
          }
          if (plainBlockRef.current) return "failed";
          await performSaveRef.current(latest);
          if (lastSaveOutcomeRef.current !== "saved") {
            return lastSaveOutcomeRef.current;
          }
        }
      },
    };
    saveHandle.current = handle;
    return () => {
      if (saveHandle.current === handle) saveHandle.current = null;
    };
  }, [saveHandle, fileId, handleReady, readCurrentContent, enqueueSaveOperation]);

  // Publish dirty state into the global registry so the Phase 2.2
  // navigation guard / browser unload handler can ask "would
  // navigating away discard unsaved work?". Always on (not gated on
  // inlineMode) — the registry is harmless when nothing reads it,
  // and keeping the contract uniform across the two hosts means the
  // legacy /addons/knowledge route benefits the moment the guard
  // rolls out.
  const isDirty =
    content !== null && content !== lastSavedRef.current;
  useDirty({ fileId, source: "knowledge-editor", dirty: isDirty });

  // Phase 3.5 (spec 2026-05-10 §D2 / hako ZWLqXgdTwt9le4dAI3U8C):
  // expose the editor's content as a (getContent, setContent) pair
  // so the inspector's EditableTagChips can run in content-mode and
  // mutate this same string instead of doing its own GET/PUT round
  // trip. Single writer (the editor's autosave) owns the
  // server etag, eliminating the inspector-vs-editor race.
  //
  // Only published once content has loaded (the registry contract
  // expects getContent() to return the actual current string, not
  // null). Re-registering on every render is fine — register()
  // replaces the entry, so the closure captured `setContent` here
  // is always current. The inner ref capture lets getContent() see
  // the latest content even though the effect only re-runs when the
  // file or load state changes.
  useEffect(() => {
    if (plainText) return;
    if (content === null) return;
    const dispose = markdownContentRegistry.register(fileId, {
      getContent: () => readCurrentContent() ?? "",
      setContent: (next) => updateContent(next),
    });
    return dispose;
    // ``content === null`` flips exactly once (load complete); after
    // that the entry stays registered until unmount. Subsequent
    // content edits flow through the ref without re-running this
    // effect, which keeps the registration stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fileId, plainText, content === null, readCurrentContent, updateContent]);

  // Pulse the registry on every content change so FileDetailContent
  // (subscribed via useSyncExternalStore) re-reads `getContent()` and
  // pushes a fresh `content` prop into the inspector's content-mode
  // tag chips. Without this, the chip's internal ref captures stale
  // content at click time, which is exactly the race Phase 3.5 set
  // out to close.
  useEffect(() => {
    if (plainText) return;
    if (content === null) return;
    markdownContentRegistry.touchContent(fileId);
  }, [fileId, plainText, content]);

  useEffect(() => {
    return () => {
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
      const latest = readCurrentContent();
      if (
        latest !== null &&
        latest !== lastSavedRef.current &&
        !plainBlockRef.current
      ) {
        // Fire-and-forget direct PUT instead of `performSave` — the
        // component is unmounting, so its `setSaveState` calls would
        // warn ("update on unmounted component") and have no UI to
        // reflect anyway. We only care that the bytes reach disk.
        void writeBody(latest, etagRef.current).catch(() => {
          // best-effort; the next mount refetches authoritative state
        });
      }
    };
    // Intentionally key on `fileId` (not `performSave`) — we want the
    // cleanup to run exactly when the editor unmounts or switches
    // files, not on every callback identity change.
  }, [fileId, readCurrentContent, writeBody]);

  const uploadFile = useCallback(
    async (file: File, placeholder: string) => {
      const isImage = file.type.startsWith("image/");
      const CHUNK_SIZE = 5 * 1024 * 1024;
      try {
        const initResult = await initUpload(drive, {
          filename: file.name,
          file_size: file.size,
          folder_path: folderPathRef.current,
          chunk_size: CHUNK_SIZE,
        });
        for (let i = 0; i < initResult.total_chunks; i++) {
          const start = i * CHUNK_SIZE;
          await uploadChunk(
            drive,
            initResult.upload_id,
            i,
            file.slice(start, Math.min(start + CHUNK_SIZE, file.size)),
          );
        }
        const fileItem = await completeUpload(drive, initResult.upload_id);
        if ("status" in fileItem && fileItem.status === "sidecar") {
          // A subtitle lands beside the videos as a sidecar with no file id,
          // so there is nothing a `loft://` link could point at.
          updateContent((prev) =>
            prev === null
              ? null
              : prev.replace(`${placeholder}\n`, "").replace(placeholder, ""),
          );
          toast.info(t("subtitleSavedBeside", { name: file.name }));
          return;
        }
        const final = isImage
          ? `![${file.name}](loft://${fileItem.id})`
          : `[${file.name}](loft://${fileItem.id})`;
        // Function replacer: a string replacement would special-case
        // `$&`/`$1`/`$$` if the filename contains `$`, mangling the
        // inserted markdown.
        updateContent((prev) =>
          prev === null ? null : prev.replace(placeholder, () => final),
        );
      } catch {
        updateContent((prev) =>
          prev === null ? null : prev.replace(placeholder, ""),
        );
        toast.error(t("uploadFailed", { name: file.name }));
      }
    },
    [drive, toast, t, updateContent],
  );

  // Keep a ref to uploadFile so native event listeners always call the
  // latest version without re-attaching on every render.
  const uploadFileRef = useRef(uploadFile);
  uploadFileRef.current = uploadFile;

  const handleDropFiles = useCallback(
    (files: File[], offset: number) => {
      const specs = files.map((file) => {
        const uuid = nextUploadPlaceholderId();
        const isImage = file.type.startsWith("image/");
        const placeholder = isImage
          ? `![${file.name} uploading...](loft://pending-${uuid})`
          : `[${file.name} uploading...](loft://pending-${uuid})`;
        return { file, placeholder };
      });
      const insertion = specs.map((s) => s.placeholder).join("\n") + "\n";
      updateContent((prev) => {
        if (prev === null) return null;
        return prev.slice(0, offset) + insertion + prev.slice(offset);
      });
      const editor = editorRef.current;
      if (editor) {
        editor.focus();
        editor.setSelection(offset + insertion.length);
      }
      for (const { file, placeholder } of specs) {
        void uploadFileRef.current(file, placeholder);
      }
    },
    [updateContent],
  );

  const handlePasteImages = useCallback(
    (files: File[], offset: number, selEnd: number) => {
      const specs = files.map((file) => {
        const uuid = nextUploadPlaceholderId();
        const placeholder = `![${file.name} uploading...](loft://pending-${uuid})`;
        return { file, placeholder };
      });
      const insertion = specs.map((s) => s.placeholder).join("\n") + "\n";
      updateContent((prev) => {
        if (prev === null) return null;
        return prev.slice(0, offset) + insertion + prev.slice(selEnd);
      });
      const editor = editorRef.current;
      if (editor) {
        editor.focus();
        editor.setSelection(offset + insertion.length);
      }
      for (const { file, placeholder } of specs) {
        void uploadFileRef.current(file, placeholder);
      }
    },
    [updateContent],
  );

  const handleKeyDown = useCallback(
    (e: KeyboardEvent) => {
      // Wiki-link autocomplete intercepts keyboard nav first. If the
      // popup is open and consumed the key (ArrowUp/Down, Enter, Esc),
      // skip the editor's own handling.
      if (
        wikiTrigger &&
        wikiAutocompleteRef.current?.handleKeyDown(e)
      ) {
        return true;
      }
      // Plain text leaves Escape to CodeMirror, whose Escape-then-Tab is
      // what moves focus out of a Tab-inserting editor.
      if (e.key === "Escape" && !plainText) {
        editorRef.current?.blur();
        return true;
      }
      return false;
    },
    [plainText, wikiTrigger],
  );

  // Inspects the editor contents around the caret to decide whether
  // a wiki-link autocomplete popup should be open and, if so, what
  // query to pass to it.
  const updateWikiTrigger = useCallback(
    (value: string, caret: number) => {
      // Walk backwards from the caret looking for ``[[``. A whitespace
      // or newline before the search character means the user is not
      // currently inside a wiki-link context — close the popup.
      let i = caret - 1;
      while (i >= 1) {
        const ch = value.charCodeAt(i);
        if (ch === 0x0a) {
          // Newline → not in a wiki-link context.
          setWikiTrigger(null);
          return;
        }
        if (ch === 0x5d /* ] */) {
          // The user typed the closing ``]`` — bail.
          setWikiTrigger(null);
          return;
        }
        if (
          ch === 0x5b /* [ */ &&
          value.charCodeAt(i - 1) === 0x5b /* [ */
        ) {
          const start = i + 1; // First character AFTER the ``[[``.
          const query = value.slice(start, caret);
          setWikiTrigger({ start, query });
          return;
        }
        i -= 1;
      }
      setWikiTrigger(null);
    },
    [],
  );

  // Compute the popup's viewport-space anchor whenever the trigger
  // moves. Re-runs on the CM6 scroller and window resize so the popup
  // follows the caret instead of getting stranded.
  useEffect(() => {
    if (!wikiTrigger) {
      setWikiAnchor(null);
      return;
    }
    const editor = editorRef.current;
    if (!editor) return;
    const compute = () => {
      const current = editorRef.current;
      if (!current) return;
      // Anchor at the position of the opening ``[[`` — wikiTrigger.start
      // is the offset right after ``[[``, so subtract 2 to land on the
      // first ``[``.
      const offset = Math.max(0, wikiTrigger.start - 2);
      try {
        const coords = current.coordsAtPos(offset);
        if (!coords) {
          setWikiAnchor(null);
          return;
        }
        setWikiAnchor({
          top: coords.top,
          left: coords.left,
          lineHeight: coords.bottom - coords.top,
        });
      } catch {
        setWikiAnchor(null);
      }
    };
    compute();
    const onScroll = () => compute();
    const onResize = () => compute();
    editor.view.scrollDOM.addEventListener("scroll", onScroll);
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      editor.view.scrollDOM.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [wikiTrigger]);

  const handleEditorChange = useCallback(
    (next: string) => {
      adoptContent(next);
      if (plainText) return;
      const head = editorRef.current?.getSelection().end ?? next.length;
      updateWikiTrigger(next, head);
    },
    [adoptContent, plainText, updateWikiTrigger],
  );

  const insertWikiLink = useCallback(
    (sel: WikiLinkSelection, shift: boolean) => {
      const editor = editorRef.current;
      const current = editor?.getContent() ?? null;
      if (!editor || current === null || !wikiTrigger) return;
      // Replace from the opening ``[[`` (triggerStart - 2) through the
      // current caret with the rendered link form.
      const linkBody =
        shift && sel.mdId ? sel.mdId : sel.basename;
      const inserted = `[[${linkBody}]]`;
      const beforeBracket = current.slice(0, wikiTrigger.start - 2);
      const afterCaret = current.slice(editor.getSelection().end);
      const newText = beforeBracket + inserted + afterCaret;
      const cursor = beforeBracket.length + inserted.length;
      updateContent(newText);
      setWikiTrigger(null);
      requestAnimationFrame(() => {
        editor.focus();
        editor.setSelection(cursor);
      });
    },
    [updateContent, wikiTrigger],
  );

  const handleToolbar = useCallback((action: EditorAction) => {
    const editor = editorRef.current;
    if (!editor) return;
    const current = editor.getContent();
    const selection = editor.getSelection();
    const { text, selStart, selEnd } = applyEditorAction(
      current,
      selection.start,
      selection.end,
      action,
    );
    updateContent(text);
    requestAnimationFrame(() => {
      editor.focus();
      editor.setSelection(selStart, selEnd);
    });
  }, [updateContent]);

  const handleFileLinkRequest = useCallback(() => {
    const editor = editorRef.current;
    if (editor) {
      savedSelRef.current = editor.getSelection();
    }
    setFileLinkModalOpen(true);
  }, []);

  const handleFileLinkInsert = useCallback(
    ({ filename, fileId }: { filename: string; fileId: string }) => {
      setFileLinkModalOpen(false);
      const editor = editorRef.current;
      if (!editor) return;
      const current = editor.getContent();
      const sel = savedSelRef.current ?? editor.getSelection();
      const inserted = `[${filename}](loft://${fileId})`;
      const newText =
        current.slice(0, sel.start) + inserted + current.slice(sel.end);
      const cursor = sel.start + inserted.length;
      updateContent(newText);
      requestAnimationFrame(() => {
        editor.focus();
        editor.setSelection(cursor);
      });
    },
    [updateContent],
  );

  const keepCurrentVersion = useCallback(() => {
    if (restoreBusyRef.current) return;
    if (plainBlockRef.current) return;
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const latest = readCurrentContent();
    if (latest !== null) {
      void performSave(latest, "explicit");
    }
  }, [performSave, readCurrentContent]);

  const handleRestoreVersion = useCallback(
    (versionId: number) => {
      if (restoreBusyRef.current) return Promise.resolve(false);
      if (plainBlockRef.current) return Promise.resolve(false);
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      const generation = fileGeneration;
      const draft = readCurrentContent();
      if (draft === null || !isCurrentGeneration(generation)) {
        return Promise.resolve(false);
      }
      const revision = contentRevisionRef.current;
      const draftWasDirty = draft !== lastSavedRef.current;
      const contentIsUnchanged = () =>
        isCurrentGeneration(generation) &&
        contentRevisionRef.current === revision &&
        readCurrentContent() === draft;

      restoreBusyRef.current = true;
      setRestoreBusy(true);
      setWikiTrigger(null);
      setFileLinkModalOpen(false);

      return enqueueSaveOperation(async () => {
        if (!contentIsUnchanged()) {
          if (isCurrentGeneration(generation)) {
            restoreBusyRef.current = false;
            setRestoreBusy(false);
          }
          return false;
        }
        setSaveState({ kind: "saving" });
        try {
          // A dirty draft is valuable history too. Preserve it explicitly in
          // this same serialized queue before reading or applying the target
          // version, then carry its returned ETag into the restore PUT.
          if (draftWasDirty) {
            const draftResult = await writeBody(
              draft,
              etagRef.current,
              "explicit",
            );
            if (!contentIsUnchanged()) return false;
            etagRef.current = draftResult.etag;
            lastSavedRef.current = draft;
            notifySaveSucceeded(generation);
          }

          const version = await getFileVersion(fileId, versionId);
          if (!contentIsUnchanged()) {
            setSaveState({
              kind: "error",
              message: t("restoreContentChanged"),
            });
            return false;
          }
          const restoredResult = await writeBody(
            plainText ? normalisePlainText(version.content) : version.content,
            etagRef.current,
            "explicit",
          );
          if (!isCurrentGeneration(generation)) return false;
          // Keep the authoritative PUT result immediately, then reload the
          // live body through the same path as external-change reload. Core
          // may inject Markdown frontmatter (notably `id:`), so the historical
          // request body is not necessarily byte-identical to what landed.
          etagRef.current = restoredResult.etag;
          const loaded = await reloadLiveContent(generation);
          if (!loaded || !isCurrentGeneration(generation)) return false;
          setSaveState({ kind: "saved", at: Date.now() });
          notifySaveSucceeded(generation);
          return true;
        } catch (err) {
          if (!isCurrentGeneration(generation)) return false;
          if (err instanceof ConflictError) {
            setSaveState({ kind: "conflict" });
          } else {
            setSaveState({
              kind: "error",
              message: (err as Error).message,
            });
          }
          return false;
        } finally {
          if (isCurrentGeneration(generation)) {
            restoreBusyRef.current = false;
            setRestoreBusy(false);
          }
        }
      });
    },
    [
      enqueueSaveOperation,
      fileGeneration,
      fileId,
      isCurrentGeneration,
      notifySaveSucceeded,
      plainText,
      readCurrentContent,
      reloadLiveContent,
      t,
      writeBody,
    ],
  );

  const cycleViewMode = useCallback(() => {
    if (plainText) {
      setViewMode(viewMode === "preview" ? "edit" : "preview");
      return;
    }
    const idx = VIEW_MODE_ROTATION.indexOf(viewMode);
    const next = VIEW_MODE_ROTATION[(idx + 1) % VIEW_MODE_ROTATION.length];
    setViewMode(next);
    // setViewMode is intentionally excluded — both branches (chrome
    // setter, local setter) are stable for the lifetime of the
    // relevant owner. Including viewMode is enough to keep the next
    // step computed against the current value.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [plainText, viewMode]);

  const markdownShortcuts = [
    {
      key: "ctrl+b",
      label: tShortcuts("bold"),
      handler: () =>
        handleToolbar({ kind: "wrap", before: "**", after: "**" }),
      editingOnly: true,
    },
    {
      key: "ctrl+i",
      label: tShortcuts("italic"),
      handler: () => handleToolbar({ kind: "wrap", before: "*", after: "*" }),
      editingOnly: true,
    },
    {
      key: "ctrl+k",
      label: tShortcuts("insertLink"),
      handler: () => handleToolbar({ kind: "link" }),
      editingOnly: true,
    },
    {
      key: "ctrl+e",
      label: tShortcuts("inlineCode"),
      handler: () => handleToolbar({ kind: "wrap", before: "`", after: "`" }),
      editingOnly: true,
    },
    {
      key: "ctrl+shift+k",
      label: tShortcuts("codeBlock"),
      handler: () => handleToolbar({ kind: "codeblock" }),
      editingOnly: true,
    },
  ];

  useShortcuts(
    "knowledge-editor",
    tShortcuts("knowledgeEditor"),
    [
      {
        key: "ctrl+s",
        label: tShortcuts("keepVersion"),
        handler: keepCurrentVersion,
        editingOnly: true,
      },
      ...(plainText ? [] : markdownShortcuts),
      {
        key: "ctrl+shift+\\",
        label: tShortcuts("cycleViewMode"),
        handler: cycleViewMode,
        editingOnly: false,
      },
    ],
    content !== null,
  );

  async function handleReloadFromServer() {
    const generation = fileGeneration;
    try {
      await reloadLiveContent(generation);
    } catch (e) {
      if (isCurrentGeneration(generation)) {
        setSaveState({ kind: "error", message: (e as Error).message });
      }
    }
  }

  async function handleOverwrite() {
    const latest = readCurrentContent();
    if (latest === null) return;
    const generation = fileGeneration;
    try {
      const loaded = await loadBody();
      if (!isCurrentGeneration(generation)) return;
      if (loaded.blocked) {
        if (saveTimerRef.current) {
          clearTimeout(saveTimerRef.current);
          saveTimerRef.current = null;
        }
        setPlainBlock({ reason: loaded.blocked, held: true });
        setSaveState({ kind: "idle" });
        return;
      }
      etagRef.current = loaded.etag;
      if (loaded.form) plainFormRef.current = loaded.form;
      await performSave(latest);
    } catch (e) {
      if (isCurrentGeneration(generation)) {
        setSaveState({ kind: "error", message: (e as Error).message });
      }
    }
  }

  function handleDelete() {
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const latest = readCurrentContent();
    if (latest !== null) {
      lastSavedRef.current = latest;
    }
    onDelete?.();
  }

  // Phase 3 fm-card (spec 2026-05-10 §D2 / hako B5QG4AcZjbn47MDErmQAO):
  // parse the editor content into a frontmatter dict + body string so
  // the preview pane can render a pinned PropertiesPanel above the
  // body and pass only the body to MarkdownPreview. PropertiesPanel
  // collapses to null on empty frontmatter, but the mocked test
  // double in unit tests does not — so we also guard the JSX with
  // ``hasFrontmatter`` to avoid rendering an empty wrapper above an
  // .md that has no metadata. Declared above the loadError /
  // content === null early returns to keep hook order stable across
  // renders.
  const { frontmatter, body, hasFrontmatter, yamlError } = useMemo(() => {
    if (content === null || plainText) {
      return {
        frontmatter: {} as Record<string, unknown>,
        body: "",
        hasFrontmatter: false,
        yamlError: null as string | null,
      };
    }
    try {
      const parsed = matter(content);
      const fm = parsed.data as Record<string, unknown>;
      return {
        frontmatter: fm,
        body: parsed.content,
        hasFrontmatter: Object.keys(fm).length > 0,
        yamlError: null as string | null,
      };
    } catch (err) {
      // Malformed YAML — fall back to treating the whole document as
      // body. The editor still shows the broken YAML so the user
      // can fix it. Surface the parse error to the preview pane so the
      // user knows why the fm-card disappeared (Phase 3 review
      // follow-up, hako ZWLqXgdTwt9le4dAI3U8C).
      const message = err instanceof Error ? err.message : String(err);
      return {
        frontmatter: {} as Record<string, unknown>,
        body: content,
        hasFrontmatter: false,
        yamlError: message,
      };
    }
  }, [content, plainText]);

  // Read is drawn only while it is shown, so typing in Edit does no work for
  // it. The search term is marked, and scrolled to, on the first Read only.
  const [highlightSpent, setHighlightSpent] = useState(false);
  const readShownRef = useRef(false);
  useEffect(() => {
    readShownRef.current = false;
    setHighlightSpent(false);
  }, [fileId]);
  const previewShown = plainText ? viewMode === "preview" : viewMode !== "edit";
  useEffect(() => {
    if (previewShown) readShownRef.current = true;
    else if (readShownRef.current) setHighlightSpent(true);
  }, [previewShown]);

  if (loadError) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-sm text-danger">
        {t("loadFailed", { error: loadError })}
      </div>
    );
  }
  if (content === null) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-sm text-text-muted">
        <Loader2 size={14} className="animate-spin" />
        {t("loading")}
      </div>
    );
  }

  const displayName = effectiveFilename.replace(/\.md$/i, "");
  const notEditable = plainBlock !== null && !plainBlock.held;
  const held = plainBlock?.held === true;
  const showReadView = viewMode === "preview";
  const plainNotice = plainBlock ? (
    <div
      className="flex items-start gap-2 border-b border-bg-border bg-bg-card px-4 py-3 text-sm text-text-muted"
      role="status"
    >
      <AlertCircle size={14} className="mt-0.5 shrink-0" />
      <span>
        {plainBlock.reason === "notUtf8" ? t("notUtf8") : t("mixedEndings")}
      </span>
    </div>
  ) : null;

  // Inline mode collapses the chrome down to status + view-mode
  // toggle; the host (FileDetailContent) already shows the title,
  // breadcrumb, delete affordance and sidebar. The default inline
  // layout is height-bounded so a 5,000-line note doesn't push other
  // sections off-screen in the legacy vertical stack. ``fillHeight``
  // opts into the document-layout canvas where the editor scrolls
  // together with the canvas footer in a single scroll context —
  // no max-h, no internal overflow. It still grows (``flex-1``) rather
  // than sizing purely to content, so a short note leaves the sections
  // below it at the bottom of the viewport instead of stranding them
  // halfway up the canvas. The growth only ever adds height: the flex
  // item's automatic minimum keeps a long note at its content size.
  let containerClass: string;
  if (inlineMode && fillHeight) {
    containerClass = "flex flex-1 flex-col";
  } else if (inlineMode) {
    containerClass = "flex max-h-[70vh] min-h-[24rem] flex-col";
  } else {
    containerClass = "flex min-h-0 flex-1 flex-col";
  }

  return (
    <div className={containerClass}>
      {chrome ? null : inlineMode ? (
        <div className="flex items-center justify-end gap-2 border-b border-bg-border px-2 py-1.5">
          <SaveIndicator state={saveState} />
          <MarkdownViewModeToggle
            mode={viewMode}
            onChange={setViewMode}
            hideSplit={isMobileWidth}
          />
        </div>
      ) : (
        <header className="flex items-center gap-3 border-b border-bg-border px-4 py-2.5">
          <button
            type="button"
            onClick={onBack}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-text-muted hover:bg-bg-elevated hover:text-text-primary md:hidden"
            aria-label={t("back")}
          >
            <ArrowLeft size={16} />
          </button>
          <div className="min-w-0 flex-1">
            <TitleField
              fileId={fileId}
              displayName={displayName}
              onRenamed={onRenamed}
            />
          </div>
          <SaveIndicator state={saveState} />
          <MarkdownViewModeToggle
            mode={viewMode}
            onChange={setViewMode}
            hideSplit={isMobileWidth}
          />
          {onDelete && (
            <button
              type="button"
              onClick={handleDelete}
              aria-label={t("delete")}
              title={t("delete")}
              className="flex h-8 w-8 items-center justify-center rounded-lg text-text-muted transition-colors hover:bg-danger/10 hover:text-danger"
            >
              <Trash2 size={14} />
            </button>
          )}
        </header>
      )}

      {viewMode !== "preview" && !plainBlock && (
        // Sticky directly below the host chrome (MarkdownDocumentLayout's
        // 48px top bar / Knowledge Page's own header) so the formatting
        // affordances stay reachable while the editor content scrolls
        // past. `top-0` anchors against the nearest scroll ancestor,
        // which is the layout's main column. The EditorToolbar's own
        // `bg-bg-card` already gives it an opaque backdrop, so we only
        // add the positioning + a low z-index here.
        <div className="sticky top-0 z-10">
          <EditorToolbar
            versionsOnly={plainText}
            frameless={frameless}
            onAction={handleToolbar}
            onFileLinkRequest={plainText ? undefined : handleFileLinkRequest}
            onKeepVersion={keepCurrentVersion}
            onOpenVersionHistory={() => requestVersionHistory(fileId)}
            disabled={restoreBusy}
          />
        </div>
      )}

      {/* Keep both panes permanently mounted so that mermaid diagrams and other
          stateful DOM do not get destroyed when switching view modes.
          CSS visibility (hidden / display:none via Tailwind) controls what the
          user sees instead of conditional rendering. */}
      {/* `flex-1` in both modes, but only the bounded mode gets
          `min-h-0`: under fillHeight the pane must be free to exceed
          the canvas (the page scrolls it), so it may only grow. The
          grid's own `align-content: normal` then stretches the single
          auto row, which is what carries the extra height down into
          the editor / preview instead of leaving dead space. */}
      <div
        className={`grid flex-1 ${
          fillHeight ? "" : "min-h-0"
        } ${viewMode === "split" ? "md:grid-cols-2" : "grid-cols-1"}`}
      >
        {viewMode !== "preview" && held && plainNotice}
        {viewMode !== "preview" && notEditable && plainNotice}
        {!notEditable && (
          <MarkdownEditor
            ref={editorRef}
            initialContent={content}
            plainText={plainText}
            onChange={handleEditorChange}
            onSelectionChange={plainText ? undefined : updateWikiTrigger}
            onKeyDown={handleKeyDown}
            onDropFiles={plainText ? undefined : handleDropFiles}
            onPasteImages={plainText ? undefined : handlePasteImages}
            fillHeight={fillHeight}
            className={`${
              fillHeight ? "w-full" : "h-full w-full"
            } bg-bg-primary ${frameless ? "[&_.cm-content]:!pl-0" : ""} ${
              viewMode === "split" ? "border-r border-bg-border" : ""
            } ${viewMode === "preview" ? "hidden" : ""}`}
            ariaLabel={plainText ? t("plainEditArea") : t("editArea")}
            placeholder={t("placeholder")}
            disabled={restoreBusy || held}
            ariaBusy={restoreBusy}
          />
        )}
        {plainText ? (
          showReadView && (
            <div
              className={`${
                fillHeight ? "min-h-[24rem]" : "h-full overflow-auto"
              } bg-bg-primary px-8 py-6`}
            >
              <div className="mx-auto max-w-3xl">
                <TextLines
                  text={content}
                  highlight={highlightSpent ? undefined : highlight}
                  onDocumentCaptureController={onDocumentCaptureController}
                />
              </div>
            </div>
          )
        ) : (
          <div
            className={`${
              fillHeight ? "min-h-[24rem]" : "h-full overflow-auto"
            } bg-bg-primary px-8 py-6 ${viewMode === "edit" ? "hidden" : ""}`}
          >
            <div className="mx-auto max-w-3xl">
              {yamlError && (
                <div
                  className="mb-6 flex items-start gap-2 rounded-xl border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger"
                  role="status"
                  title={yamlError}
                >
                  <AlertCircle size={14} className="mt-0.5 shrink-0" />
                  <span className="break-anywhere">{t("yamlError")}</span>
                </div>
              )}
              {hasFrontmatter && (
                <div className="mb-6">
                  <PropertiesPanel frontmatter={frontmatter} hideTags />
                </div>
              )}
              <MarkdownPreview
                source={body}
                chrome={false}
                className="h-full"
                drive={drive}
                highlight={
                  viewMode === "edit" || highlightSpent ? undefined : highlight
                }
                wikiResolution={wikiResolution}
                onDocumentCaptureController={onDocumentCaptureController}
              />
            </div>
          </div>
        )}
      </div>

      {!plainBlock && (
        <VersionHistoryPanel
          fileId={fileId}
          refreshKey={savedRefetchSeq}
          onRestore={handleRestoreVersion}
          rawPreview={plainText}
          frameless={frameless}
        />
      )}

      {wikiTrigger && (
        <WikiLinkAutocomplete
          drive={drive}
          query={wikiTrigger.query}
          onSelect={insertWikiLink}
          onClose={() => setWikiTrigger(null)}
          handleRef={wikiAutocompleteRef}
          anchor={wikiAnchor}
        />
      )}

      {/*
        PR-6: render the overlay modals into ``document.body`` via
        ``createPortal`` so they are not trapped by ancestor ``transform``
        / ``contain`` / ``overflow`` rules. When the editor is inline-
        mounted inside ``FileDetailContent`` (Phase 2 PR-3 onwards), the
        scroll container above us would otherwise clip a ``fixed`` modal
        and clash with the global ``<DirtyBlocker />`` dialog at the same
        z-index. (Phase 2 PR-6, hako RGstVXy42Bfw-FlpP8hCx.)
      */}
      {saveState.kind === "conflict" &&
        typeof document !== "undefined" &&
        createPortal(
          <ConflictModal
            onReload={handleReloadFromServer}
            onOverwrite={handleOverwrite}
            onDismiss={() => setSaveState({ kind: "idle" })}
          />,
          document.body,
        )}
      {fileLinkModalOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <FileLinkModal
            drive={drive}
            onSelect={handleFileLinkInsert}
            onClose={() => setFileLinkModalOpen(false)}
          />,
          document.body,
        )}
    </div>
  );
}

function TitleField({
  fileId,
  displayName,
  onRenamed,
}: {
  fileId: string;
  displayName: string;
  onRenamed?: (newFilename: string) => void;
}) {
  const t = useTranslations("knowledge.editor.title");
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(displayName);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!editing) setValue(displayName);
  }, [displayName, editing]);

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing]);

  async function commit() {
    const trimmed = value.trim();
    if (!trimmed || trimmed === displayName) {
      setEditing(false);
      setValue(displayName);
      setError(null);
      return;
    }
    const clean = trimmed.endsWith(".md") ? trimmed : `${trimmed}.md`;
    setSaving(true);
    setError(null);
    try {
      const updated = await renameFile(fileId, clean);
      onRenamed?.(updated.filename);
      setEditing(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  if (!editing) {
    return (
      <button
        type="button"
        onClick={() => setEditing(true)}
        title={t("editHint")}
        className="block w-full truncate rounded-lg px-1 py-0.5 text-left text-base font-semibold text-text-primary hover:bg-bg-elevated"
      >
        {displayName}
      </button>
    );
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        commit();
      }}
      className="flex items-center gap-2"
    >
      <input
        ref={inputRef}
        type="text"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onBlur={() => {
          if (!saving) commit();
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            setEditing(false);
            setValue(displayName);
            setError(null);
          }
        }}
        disabled={saving}
        aria-label={t("label")}
        className="w-full rounded-lg border border-bg-border bg-bg-primary px-2 py-1 text-base font-semibold text-text-primary focus:border-focus-ring focus:outline-none focus:ring-1 focus:ring-focus-ring"
      />
      {error && (
        <span className="text-xs text-danger" title={error}>
          <AlertCircle size={12} />
        </span>
      )}
    </form>
  );
}

function SaveIndicator({ state }: { state: SaveState }) {
  const t = useTranslations("knowledge.editor.status");
  if (state.kind === "idle") return <span className="w-16" />;
  if (state.kind === "saving")
    return (
      <span className="flex items-center gap-1 text-xs text-text-muted">
        <Loader2 size={12} className="animate-spin" />
        {t("saving")}
      </span>
    );
  if (state.kind === "saved")
    return (
      <span className="flex items-center gap-1 text-xs text-text-muted">
        <CheckCircle2 size={12} className="text-accent-teal" />
        {t("saved")}
      </span>
    );
  if (state.kind === "unchanged")
    return (
      <span className="flex items-center gap-1 text-xs text-text-muted">
        <CheckCircle2 size={12} />
        {t("noChanges")}
      </span>
    );
  if (state.kind === "conflict")
    return (
      <span className="flex items-center gap-1 text-xs text-danger">
        <AlertCircle size={12} />
        {t("conflict")}
      </span>
    );
  return (
    <span
      className="flex max-w-[180px] items-center gap-1 truncate text-xs text-danger"
      title={state.message}
    >
      <AlertCircle size={12} />
      {state.message}
    </span>
  );
}

function ConflictModal({
  onReload,
  onOverwrite,
  onDismiss,
}: {
  onReload: () => void;
  onOverwrite: () => void;
  onDismiss: () => void;
}) {
  const t = useTranslations("knowledge.editor.conflict");
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 animate-fade-in">
      <div className="w-full max-w-md rounded-xl border border-bg-border bg-bg-card p-6 shadow-lg animate-fade-in-scale">
        <div className="mb-3 flex items-center gap-2 text-danger">
          <AlertCircle size={18} />
          <h3 className="text-base font-semibold text-text-primary">
            {t("title")}
          </h3>
        </div>
        <p className="mb-6 text-sm text-text-muted">{t("description")}</p>
        <div className="flex flex-col gap-2">
          <button
            type="button"
            onClick={onReload}
            className="rounded-lg bg-accent-cta px-4 py-2 text-sm font-medium text-white hover:bg-accent-hover"
          >
            {t("reload")}
          </button>
          <button
            type="button"
            onClick={onOverwrite}
            className="rounded-lg border border-bg-border bg-bg-elevated px-4 py-2 text-sm text-text-primary hover:border-accent/40"
          >
            {t("overwrite")}
          </button>
          <button
            type="button"
            onClick={onDismiss}
            className="rounded-lg px-4 py-2 text-sm text-text-muted hover:bg-bg-elevated"
          >
            {t("dismiss")}
          </button>
        </div>
      </div>
    </div>
  );
}
