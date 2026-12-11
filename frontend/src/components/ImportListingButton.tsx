import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { Link } from "react-router-dom";
import client from "@/api/client";

const MAX_PDF_BYTES = 10 * 1024 * 1024;

type ImportKind = "url" | "pdf";
type ImportInput = { kind: "url"; url: string } | { kind: "pdf"; file: File };

interface ImportResponse {
  favorite_id: number;
  listing: { title: string };
  created: boolean;
}

export default function ImportListingButton() {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<ImportKind>("url");
  const [url, setUrl] = useState("");
  const [pdf, setPdf] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const { data: userStatus } = useQuery<{ has_api_key: boolean }>({
    queryKey: ["user-status"],
    queryFn: () => client.get("/auth/me").then((r) => r.data),
    staleTime: Infinity,
  });

  const mutation = useMutation<ImportResponse, AxiosError<{ detail?: unknown }>, ImportInput>({
    mutationFn: async (input) => {
      if (input.kind === "url") {
        return (await client.post("/listings/import", { url: input.url })).data;
      }
      return (await client.post("/listings/import-pdf", input.file, {
        headers: { "Content-Type": "application/pdf" },
      })).data;
    },
    onSuccess: (data) => {
      setUrl("");
      setPdf(null);
      if (inputRef.current && inputRef.current.type === "file") {
        inputRef.current.value = "";
      }
      queryClient.invalidateQueries({ queryKey: ["favorites"] });
      queryClient.invalidateQueries({ queryKey: ["favorite", String(data.favorite_id)] });
    },
    onError: (err) => {
      const detail = err.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Import failed. Please try again.");
    },
  });

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open, kind]);

  if (!userStatus?.has_api_key) return null;

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium text-indigo-600 bg-indigo-50 hover:bg-indigo-100 rounded-lg transition-colors"
      >
        <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v12m-4-4 4 4 4-4M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" />
        </svg>
        Import listing
      </button>
    );
  }

  const canSubmit = kind === "url" ? Boolean(url.trim()) : Boolean(pdf);
  const inputClassName = "w-full sm:w-72 min-w-0 px-3 py-1.5 text-sm border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent disabled:opacity-50";

  return (
    <form
      className="flex w-full flex-col gap-2 sm:w-auto"
      onSubmit={(event) => {
        event.preventDefault();
        if (!canSubmit || mutation.isPending) return;
        setError(null);
        if (kind === "url") mutation.mutate({ kind, url: url.trim() });
        else if (pdf) mutation.mutate({ kind, file: pdf });
      }}
    >
      <div className="inline-flex self-start rounded-lg bg-gray-100 p-0.5" role="group" aria-label="Import format">
        {(["url", "pdf"] as const).map((option) => (
          <button
            key={option}
            type="button"
            aria-pressed={kind === option}
            disabled={mutation.isPending}
            onClick={() => {
              if (kind === option) return;
              setKind(option);
              setPdf(null);
              setError(null);
              mutation.reset();
            }}
            className={`rounded-md px-3 py-1 text-sm font-medium ${kind === option ? "bg-white text-indigo-700 shadow-sm" : "text-gray-600 hover:text-gray-900"}`}
          >
            {option === "url" ? "URL" : "PDF"}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {kind === "url" ? (
          <input
            key="url"
            ref={inputRef}
            type="url"
            aria-label="Listing URL"
            value={url}
            onChange={(event) => {
              setUrl(event.target.value);
              setError(null);
              mutation.reset();
            }}
            placeholder="Paste listing URL..."
            disabled={mutation.isPending}
            className={inputClassName}
          />
        ) : (
          <input
            key="pdf"
            ref={inputRef}
            type="file"
            aria-label="Listing PDF"
            aria-describedby="listing-pdf-help"
            accept=".pdf,application/pdf"
            onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              mutation.reset();
              if (file && file.size > MAX_PDF_BYTES) {
                setPdf(null);
                setError("The PDF must be at most 10 MB.");
                event.currentTarget.value = "";
                return;
              }
              setError(null);
              setPdf(file ?? null);
            }}
            disabled={mutation.isPending}
            className={`${inputClassName} file:mr-2 file:rounded file:border-0 file:bg-indigo-50 file:px-2 file:py-0.5 file:text-indigo-700`}
          />
        )}
        <button
          type="submit"
          disabled={!canSubmit || mutation.isPending}
          className="shrink-0 rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white transition-colors hover:bg-indigo-700 disabled:opacity-50"
        >
          {mutation.isPending ? "Importing…" : "Import"}
        </button>
        <button
          type="button"
          onClick={() => {
            setOpen(false);
            setKind("url");
            setUrl("");
            setPdf(null);
            setError(null);
            mutation.reset();
          }}
          disabled={mutation.isPending}
          className="shrink-0 px-2 py-1.5 text-sm text-gray-500 hover:text-gray-700 disabled:opacity-50"
        >
          {mutation.isSuccess ? "Close" : "Cancel"}
        </button>
      </div>
      {kind === "pdf" && (
        <p id="listing-pdf-help" className="text-xs text-gray-500">
          One listing per PDF, up to 10 MB and 12 pages.
        </p>
      )}
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {mutation.data && (
        <p role="status" className="text-sm text-green-700">
          {mutation.data.created ? "Added to favorites: " : "In favorites: "}
          <Link to={`/favorites/${mutation.data.favorite_id}`} className="font-medium underline">
            {mutation.data.listing.title}
          </Link>
        </p>
      )}
    </form>
  );
}
