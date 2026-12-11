import { useState } from "react";
import client from "@/api/client";

export default function OpenBrochureButton({ favoriteId }: { favoriteId: number }) {
  const [opening, setOpening] = useState(false);
  const [failed, setFailed] = useState(false);

  const openBrochure = async () => {
    // Open synchronously so browsers allow the new tab before the request completes.
    const tab = window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    setOpening(true);
    setFailed(false);
    try {
      const { data } = await client.get<Blob>(`/favorites/${favoriteId}/brochure`, {
        responseType: "blob",
      });
      const url = URL.createObjectURL(data);
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      if (tab && !tab.closed) {
        tab.location.replace(url);
      } else if (!tab) {
        const download = document.createElement("a");
        download.href = url;
        download.download = "listing.pdf";
        document.body.append(download);
        download.click();
        download.remove();
      }
    } catch {
      tab?.close();
      setFailed(true);
    } finally {
      setOpening(false);
    }
  };

  return (
    <div>
      <button
        type="button"
        onClick={openBrochure}
        disabled={opening}
        className="inline-flex min-h-11 items-center text-sm font-medium text-indigo-600 hover:text-indigo-800 hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:opacity-50"
      >
        {opening ? "Opening PDF…" : "Open original PDF"}
      </button>
      {failed && <p role="alert" className="text-sm text-red-600">Could not open the PDF. Please try again.</p>}
    </div>
  );
}
