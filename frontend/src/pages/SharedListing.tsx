import { Link, Navigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import publicClient from "@/api/publicClient";
import ListingDetailView, { type ListingDisplayData } from "@/components/ListingDetailView";
import ErrorBox from "@/components/ErrorBox";
import { useAuth } from "@/context/AuthContext";

interface FavoriteAccess {
  favorite_id?: number;
  requires_login?: boolean;
}

export default function SharedListing() {
  const { token = "" } = useParams();
  const { token: loginToken, logout } = useAuth();
  const favorite = useQuery<FavoriteAccess>({
    queryKey: ["shared-favorite", token, loginToken],
    queryFn: async () => {
      try {
        // Use the client without login redirects so expired sessions can still view public links.
        const response = await publicClient.get(`/public/listings/${encodeURIComponent(token)}/favorite`, {
          headers: { Authorization: `Bearer ${loginToken}` },
        });
        return response.data as FavoriteAccess;
      } catch (error) {
        const status = (error as { response?: { status?: number } }).response?.status;
        if (status === 401) return { requires_login: true };
        if (status === 403 || status === 404) return {};
        throw error;
      }
    },
    enabled: !!loginToken,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const { data, isPending, isError, error, refetch } = useQuery<ListingDisplayData>({
    queryKey: ["public-listing", token],
    queryFn: () => publicClient.get(`/public/listings/${encodeURIComponent(token)}`).then((response) => response.data),
    enabled: !loginToken || (favorite.isSuccess && !favorite.data.favorite_id),
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: 60_000,
    retry: false,
  });
  const unavailable = isError && (error as { response?: { status?: number } }).response?.status === 404;

  if (loginToken && favorite.data?.favorite_id) return <Navigate to={`/favorites/${favorite.data.favorite_id}`} replace />;

  return (
    <div className="min-h-screen bg-gray-50">
      <header className="border-b border-gray-200 bg-white px-4 py-5 sm:px-6">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3">
          <div className="text-lg font-semibold text-gray-950">Nestswipe <span className="ml-2 text-sm font-normal text-gray-500">Shared listing</span></div>
          {(!loginToken || favorite.data?.requires_login) && (
            <Link to={`/login?redirect=${encodeURIComponent(`/s/${token}`)}`} onClick={logout} className="text-sm font-medium text-indigo-600 hover:text-indigo-800">Sign in to Nestswipe</Link>
          )}
        </div>
      </header>
      <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 sm:py-8">
        {loginToken && favorite.isError ? (
          <ErrorBox message="Could not check your access to this listing." onRetry={() => favorite.refetch()} />
        ) : isPending || (loginToken && favorite.isPending) ? <p className="text-gray-500">Loading listing…</p> : unavailable ? (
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
