import { useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import publicClient from "@/api/publicClient";
import ListingDetailView, { type ListingDisplayData } from "@/components/ListingDetailView";
import ErrorBox from "@/components/ErrorBox";

export default function SharedListing() {
  const { token = "" } = useParams();
  const { data, isPending, isError, error, refetch } = useQuery<ListingDisplayData>({
    queryKey: ["public-listing", token],
    queryFn: () => publicClient.get(`/public/listings/${encodeURIComponent(token)}`).then((response) => response.data),
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: 60_000,
    retry: false,
  });
  const unavailable = isError && (error as { response?: { status?: number } }).response?.status === 404;

  return (
    <div className="min-h-screen bg-gray-50">
      <header className="border-b border-gray-200 bg-white px-4 py-5 sm:px-6">
        <div className="mx-auto max-w-6xl text-lg font-semibold text-gray-950">Nestswipe <span className="ml-2 text-sm font-normal text-gray-500">Shared listing</span></div>
      </header>
      <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 sm:py-8">
        {isPending ? <p className="text-gray-500">Loading listing…</p> : unavailable ? (
          <p className="text-gray-600">This shared listing is unavailable.</p>
        ) : isError ? (
          <ErrorBox message="Could not load this shared listing." onRetry={() => refetch()} />
        ) : data ? (
          <ListingDetailView key={token} listing={data} priceHistory={[]} />
        ) : null}
      </div>
    </div>
  );
}
