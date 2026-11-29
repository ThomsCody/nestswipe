import { useCallback, useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import client from "@/api/client";

interface ShareLink {
  url: string | null;
}

function ShareDialog({ children, onClose, triggerRef }: {
  children: ReactNode;
  onClose: () => void;
  triggerRef: RefObject<HTMLButtonElement>;
}) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const headingId = useId();

  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    const trigger = triggerRef.current;
    document.body.style.overflow = "hidden";
    closeRef.current?.focus();

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      } else if (event.key === "Tab") {
        const elements = dialogRef.current?.querySelectorAll<HTMLElement>(
          'button:not([disabled]), a[href], input:not([disabled]), [tabindex="0"]',
        );
        if (!elements?.length) return;
        const first = elements[0]!;
        const last = elements[elements.length - 1]!;
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    }

    function keepFocusInDialog(event: FocusEvent) {
      if (event.target instanceof Node && !dialogRef.current?.contains(event.target)) closeRef.current?.focus();
    }

    document.addEventListener("keydown", handleKeyDown);
    document.addEventListener("focusin", keepFocusInDialog);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("focusin", keepFocusInDialog);
      document.body.style.overflow = previousOverflow;
      trigger?.focus();
    };
  }, [onClose, triggerRef]);

  return createPortal(
    <div
      data-dd-privacy="hidden"
      className="fixed inset-0 z-[60] flex items-center justify-center overflow-y-auto bg-gray-950/45 px-4 py-6 backdrop-blur-sm"
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={headingId} className="max-h-[calc(100dvh-3rem)] w-full max-w-lg overflow-y-auto rounded-2xl bg-white p-5 shadow-xl ring-1 ring-black/5 sm:p-6">
        <div className="flex items-center justify-between gap-4">
          <h2 id={headingId} className="text-xl font-semibold text-gray-950">Share listing</h2>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="Close sharing" className="-mr-2 flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-gray-500 hover:bg-gray-100 hover:text-gray-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500">
            <svg aria-hidden="true" className="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.8}>
              <path strokeLinecap="round" strokeLinejoin="round" d="m6 6 12 12M6 18 18 6" />
            </svg>
          </button>
        </div>
        {children}
      </div>
    </div>,
    document.body,
  );
}

export default function ShareFavorite({ favoriteId }: { favoriteId: number }) {
  const queryClient = useQueryClient();
  const queryKey = ["favorite-share", favoriteId];
  const triggerRef = useRef<HTMLButtonElement>(null);
  const openRef = useRef(false);
  const sessionRef = useRef(0);
  const [isOpen, setIsOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [copying, setCopying] = useState(false);

  useEffect(() => () => { openRef.current = false; }, []);

  async function copyLink(url: string, session: number) {
    setCopying(true);
    setMessage("");
    try {
      await navigator.clipboard.writeText(url);
      if (openRef.current && session === sessionRef.current) setMessage("Link copied.");
    } catch {
      if (openRef.current && session === sessionRef.current) setMessage("Select and copy the link below.");
    } finally {
      if (openRef.current && session === sessionRef.current) setCopying(false);
    }
  }

  const mutation = useMutation({
    mutationFn: async ({ action }: { action: "create" | "replace" | "revoke"; session: number }) => {
      setMessage("");
      await queryClient.cancelQueries({ queryKey });
      const endpoint = `/favorites/${favoriteId}/share`;
      if (action === "revoke") {
        await client.delete(endpoint);
        return { url: null } satisfies ShareLink;
      }
      const response = await (action === "replace" ? client.put(endpoint) : client.post(endpoint));
      return response.data as ShareLink;
    },
    onSuccess: async (data, { session }) => {
      queryClient.setQueryData(queryKey, data);
      if (!openRef.current || session !== sessionRef.current) return;
      if (data.url) await copyLink(data.url, session);
      else setMessage("Sharing stopped. The previous link is unavailable.");
    },
  });

  const share = useQuery<ShareLink>({
    queryKey,
    queryFn: ({ signal }) => client.get(`/favorites/${favoriteId}/share`, { signal }).then((response) => response.data),
    enabled: !mutation.isPending,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: true,
  });

  const closeDialog = useCallback(() => {
    openRef.current = false;
    setIsOpen(false);
    setCopying(false);
  }, []);

  function openDialog() {
    sessionRef.current += 1;
    openRef.current = true;
    setMessage("");
    if (!mutation.isPending) {
      mutation.reset();
      void share.refetch();
    }
    setIsOpen(true);
  }

  function updateSharing(action: "create" | "replace" | "revoke") {
    mutation.mutate({ action, session: sessionRef.current });
  }

  const url = share.data?.url;
  const sharingEnabled = !!url;
  const busy = mutation.isPending || copying;
  const previousSessionPending = mutation.isPending && mutation.variables?.session !== sessionRef.current;
  const loading = share.isPending || share.isFetching || previousSessionPending;
  const buttonClass = "min-h-11 rounded-lg border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50";

  return (
    <>
      <button ref={triggerRef} type="button" aria-label={sharingEnabled ? "Sharing enabled. Manage shared link" : "Share listing"} title={sharingEnabled ? "Sharing enabled. Manage shared link" : "Share listing"} aria-haspopup="dialog" aria-expanded={isOpen} onClick={openDialog} className={`flex h-11 min-h-11 w-11 min-w-11 items-center justify-center rounded-full focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 ${sharingEnabled ? "bg-indigo-100 text-indigo-700 hover:bg-indigo-200" : "text-gray-500 hover:bg-gray-100 hover:text-gray-900"}`}>
        <svg aria-hidden="true" className="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.8}>
          <path strokeLinecap="round" strokeLinejoin="round" d={sharingEnabled ? "M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" : "M12 16V3m-4 4 4-4 4 4M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"} />
        </svg>
      </button>
      {isOpen && (
        <ShareDialog onClose={closeDialog} triggerRef={triggerRef}>
          <p className="mt-2 text-sm leading-6 text-gray-500">Anyone with the link can view the listing. Your comments and follow-up details remain private.</p>
          {loading ? <p className="mt-4 text-sm text-gray-500">{previousSessionPending ? "Updating sharing…" : "Loading sharing settings…"}</p> : share.isError ? (
            <div className="mt-4">
              <p role="alert" className="text-sm text-red-600">Could not load sharing settings.</p>
              <button type="button" className={`${buttonClass} mt-2`} onClick={() => share.refetch()}>Retry</button>
            </div>
          ) : (
            <>
              <div className="mt-5 flex flex-wrap gap-2">
                {url ? (
                  <>
                    <button type="button" className={buttonClass} disabled={busy} onClick={() => void copyLink(url, sessionRef.current)}>Copy link</button>
                    <button type="button" className={buttonClass} disabled={busy} onClick={() => updateSharing("replace")}>Replace link</button>
                    <button type="button" className={buttonClass} disabled={busy} onClick={() => updateSharing("revoke")}>Stop sharing</button>
                  </>
                ) : (
                  <button type="button" className={buttonClass} disabled={busy} onClick={() => updateSharing("create")}>
                    {mutation.isPending ? "Creating link…" : "Create and copy link"}
                  </button>
                )}
              </div>
              {mutation.isError && mutation.variables?.session === sessionRef.current && <p role="alert" className="mt-3 text-sm text-red-600">Could not update sharing. Please try again.</p>}
              {message && <p role="status" className="mt-3 text-sm text-gray-600">{message}</p>}
              {url && (
                <div className="mt-4 space-y-3">
                  <input aria-label="Share link" readOnly value={url} onFocus={(event) => event.target.select()} className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm text-gray-600" />
                  <a href={url} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center text-sm font-medium text-indigo-600 hover:text-indigo-800">Preview shared listing</a>
                  <p className="border-t border-gray-100 pt-3 text-xs leading-5 text-gray-500">Replacing or stopping sharing disables the previous link. Removing this favorite also stops sharing.</p>
                </div>
              )}
            </>
          )}
        </ShareDialog>
      )}
    </>
  );
}
