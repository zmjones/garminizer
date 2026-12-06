/** Strava OAuth connection and activity-matching controls on Sync & settings. */
import { useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Link2Off, Loader2, RefreshCw } from "lucide-react";
import { useState } from "react";
import { api } from "@/api/client";
import { Card, StatusPill } from "@/components/ui";
import { fmtNumber } from "@/lib/format";

export function StravaCard() {
  const qc = useQueryClient();
  const status = api.useQuery("get", "/api/strava/status");
  const saveCfg = api.useMutation("post", "/api/strava/config", {
    onSuccess: () => void qc.invalidateQueries(),
  });
  const syncMut = api.useMutation("post", "/api/strava/sync", {
    onSuccess: () => void qc.invalidateQueries(),
  });
  const disconnect = api.useMutation("delete", "/api/strava/disconnect", {
    onSuccess: () => void qc.invalidateQueries(),
  });

  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [syncTitles, setSyncTitles] = useState(true);
  const [syncGear, setSyncGear] = useState(true);

  const s = status.data;

  return (
    <Card
      title="Strava link"
      subtitle="Match Garmin activities with Strava to add direct links and optional ride titles"
      actions={
        s ? (
          <StatusPill
            status={s.connected ? "good" : null}
            label={s.connected ? "Connected" : s.configured ? "Ready to authorize" : "Not set up"}
          />
        ) : undefined
      }
    >
      {s?.connected ? (
        <div className="flex flex-col gap-3 text-sm">
          <p className="text-ink-2">
            Connected{s.athlete_name ? ` as ${s.athlete_name}` : ""}.{" "}
            <span className="font-medium text-ink tabular">
              {fmtNumber(s.matched_count)} of {fmtNumber(s.total_activities)}
            </span>{" "}
            activities linked to Strava.
          </p>
          <label className="flex items-center gap-2 text-xs text-ink-2">
            <input
              type="checkbox"
              checked={syncTitles}
              onChange={(e) => setSyncTitles(e.target.checked)}
              className="accent-[var(--accent)]"
            />
            Sync Strava activity titles (preserved across Garmin syncs)
          </label>
          <label className="flex items-center gap-2 text-xs text-ink-2">
            <input
              type="checkbox"
              checked={syncGear}
              onChange={(e) => setSyncGear(e.target.checked)}
              className="accent-[var(--accent)]"
            />
            Sync bikes &amp; shoes (gear) from Strava
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={syncMut.isPending}
              onClick={() =>
                syncMut.mutate({
                  body: { max_pages: 15, sync_titles: syncTitles, sync_gear: syncGear },
                })
              }
              className="inline-flex items-center gap-1.5 rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
            >
              {syncMut.isPending ? (
                <Loader2 size={14} className="animate-spin" aria-hidden />
              ) : (
                <RefreshCw size={14} aria-hidden />
              )}
              {syncMut.isPending ? "Syncing…" : "Sync Strava activities & gear"}
            </button>
            <button
              type="button"
              disabled={disconnect.isPending}
              onClick={() => disconnect.mutate({})}
              className="inline-flex items-center gap-1.5 rounded-control border border-line bg-surface-2 px-3 py-1.5 text-xs font-medium text-ink-2 hover:text-ink"
            >
              <Link2Off size={14} aria-hidden />
              Disconnect
            </button>
          </div>
          {syncMut.data && (
            <p className="text-xs text-ink-2">
              Checked {fmtNumber(syncMut.data.fetched)} Strava activities ·{" "}
              <span className="font-medium text-ink">
                {fmtNumber(syncMut.data.matched)} updated
              </span>{" "}
              ({fmtNumber(syncMut.data.total_matched)} total linked)
              {syncMut.data.gear_synced > 0 &&
                ` · ${fmtNumber(syncMut.data.gear_synced)} gear items (${fmtNumber(syncMut.data.gear_links)} rides linked)`}
              .
            </p>
          )}
          {syncMut.error && (
            <p className="text-xs text-red-500">
              {String((syncMut.error as { detail?: string }).detail ?? "Sync failed")}
            </p>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3 text-sm">
          <p className="text-xs text-ink-2">
            Create a personal Strava API app at{" "}
            <a
              href="https://www.strava.com/settings/api"
              target="_blank"
              rel="noreferrer"
              className="font-medium text-accent underline"
            >
              strava.com/settings/api
            </a>{" "}
            with Authorization Callback Domain set to{" "}
            <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[11px] text-ink">
              {s?.callback_url ? new URL(s.callback_url).hostname : window.location.hostname}
            </code>
            , then enter your Client ID and Client Secret below.
          </p>
          <form
            className="grid gap-2 sm:grid-cols-2"
            onSubmit={(e) => {
              e.preventDefault();
              saveCfg.mutate({
                body: { client_id: clientId || s?.client_id || "", client_secret: clientSecret },
              });
            }}
          >
            <input
              type="text"
              placeholder={s?.client_id ? `Client ID (${s.client_id})` : "Strava Client ID"}
              value={clientId}
              onChange={(e) => setClientId(e.target.value)}
              className="rounded-control border border-line bg-surface-2 px-2.5 py-1.5 text-xs text-ink"
              required={!s?.client_id}
            />
            <input
              type="password"
              placeholder="Strava Client Secret"
              value={clientSecret}
              onChange={(e) => setClientSecret(e.target.value)}
              className="rounded-control border border-line bg-surface-2 px-2.5 py-1.5 text-xs text-ink"
              required
            />
            <div className="flex flex-wrap items-center gap-2 sm:col-span-2">
              <button
                type="submit"
                disabled={saveCfg.isPending}
                className="rounded-control border border-line bg-surface-2 px-3 py-1.5 text-xs font-medium text-ink hover:bg-hover disabled:opacity-50"
              >
                {saveCfg.isPending ? "Saving…" : "Save credentials"}
              </button>
              {s?.authorize_url && (
                <a
                  href={s.authorize_url}
                  className="inline-flex items-center gap-1.5 rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-white hover:opacity-90"
                >
                  Authorize with Strava
                  <ExternalLink size={13} aria-hidden />
                </a>
              )}
            </div>
          </form>
        </div>
      )}
    </Card>
  );
}
