<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { apiFetch } from '$lib/api';
	import { messages } from '$lib/stores/websocket';
	import { addNewMatch } from '$lib/utils/newMatch';
	import type { NewMatchMsg } from '$lib/types/ws';
	import { RefreshCw, AlertCircle, Bell } from 'lucide-svelte';
	import NewMatchesFeed from '$lib/components/NewMatchesFeed.svelte';
	import TodayLoop from '$lib/components/TodayLoop.svelte';
	import WeekStats from '$lib/components/WeekStats.svelte';
	import SourceHealthPills from '$lib/components/SourceHealthPills.svelte';
	import ReadyStrip from '$lib/components/ReadyStrip.svelte';
	import type { TodayResponse } from '$lib/types/today';
	import type { SetupStatus } from '$lib/types/api';
	import { ONBOARDING_DISMISSED_KEY, shouldAutoRedirect } from '$lib/utils/onboarding';

	let data = $state<TodayResponse | null>(null);
	let loop = $state<ReturnType<typeof TodayLoop> | null>(null);
	let loading = $state(true);
	let error = $state('');
	let refreshing = $state(false);

	/**
	 * First-run gate: if setup is incomplete, send the user to `/onboarding`.
	 *
	 * To avoid a redirect loop (the onboarding page never redirects back) and to
	 * respect "do this later", we only auto-redirect once per session — guarded by
	 * a `sessionStorage` flag set the moment we redirect. Returns true when a
	 * redirect was triggered so the caller can skip loading the dashboard.
	 */
	async function maybeRedirectToOnboarding(): Promise<boolean> {
		let dismissed = false;
		try {
			dismissed = sessionStorage.getItem(ONBOARDING_DISMISSED_KEY) === 'true';
		} catch {
			// sessionStorage unavailable (private mode) — treat as not dismissed.
		}
		if (dismissed) return false;

		try {
			const status = await apiFetch<SetupStatus>('/api/settings/status');
			if (shouldAutoRedirect(status, dismissed)) {
				try {
					sessionStorage.setItem(ONBOARDING_DISMISSED_KEY, 'true');
				} catch {
					// best-effort; the onboarding page itself does not redirect, so no loop.
				}
				await goto('/onboarding');
				return true;
			}
		} catch {
			// Status check is best-effort: never block the dashboard on it.
		}
		return false;
	}

	async function load() {
		try {
			if (await maybeRedirectToOnboarding()) return;
			data = await apiFetch<TodayResponse>('/api/today');
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Failed to load today dashboard';
		} finally {
			loading = false;
		}
	}

	async function refresh() {
		if (refreshing) return;
		refreshing = true;
		error = '';
		void loop?.load();
		try {
			data = await apiFetch<TodayResponse>('/api/today');
		} catch (e: unknown) {
			error = e instanceof Error ? e.message : 'Refresh failed';
		} finally {
			refreshing = false;
		}
	}

	// Web Notifications need a one-time grant from a user gesture (the button below).
	let notifyPermission = $state<NotificationPermission | 'unsupported'>('unsupported');

	async function enableNotifications() {
		notifyPermission = await Notification.requestPermission();
	}

	/** A match the monitor just found: show it at the top and raise a desktop notification. */
	function onNewMatch(msg: NewMatchMsg) {
		if (data) data.new_matches = addNewMatch(data.new_matches, msg);
		if (notifyPermission !== 'granted') return;
		try {
			const where = msg.location ? ` (${msg.location})` : '';
			const n = new Notification(`New match ${Math.round(msg.score)}`, {
				body: `${msg.title} — ${msg.company}${where}`,
				tag: `match-${msg.match_id}`
			});
			n.onclick = () => window.open(msg.url, '_blank', 'noopener');
		} catch {
			// Some browsers only allow notifications from a service worker; the list still updates.
		}
	}

	onMount(() => {
		load();
		if ('Notification' in window) notifyPermission = Notification.permission;
		// The store keeps a backlog and replays it on subscribe: only frames that
		// arrive while this page is open count, so skip that first synchronous call.
		let live = false;
		const unsubscribe = messages.subscribe((msgs) => {
			const last = msgs[msgs.length - 1];
			if (live && last?.type === 'new_match') onNewMatch(last);
		});
		live = true;
		return unsubscribe;
	});
</script>

<!-- Header -->
<div class="mb-6 flex items-end justify-between">
	<div>
		<h1 class="text-3xl font-semibold tracking-tight">Today</h1>
		<p class="text-muted-foreground mt-1 text-sm">Your job search, at a glance.</p>
	</div>
	<div class="flex items-center gap-2">
		{#if notifyPermission === 'default'}
			<button
				onclick={enableNotifications}
				class="hover:bg-accent/60 flex items-center gap-2 rounded-lg border border-border/70 px-3 py-1.5 text-xs transition-colors"
			>
				<Bell size={13} />
				Notify me
			</button>
		{/if}
		<button
			onclick={refresh}
			disabled={refreshing || loading}
			class="bg-card hover:bg-accent flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs transition-colors disabled:opacity-50"
		>
			<RefreshCw size={13} class={refreshing ? 'animate-spin' : ''} />
			{refreshing ? 'Refreshing…' : 'Refresh'}
		</button>
	</div>
</div>

{#if error}
	<div
		class="mb-4 flex items-center gap-2 rounded-md border border-red-500/20 bg-red-500/10 px-3 py-2 text-xs text-red-400"
	>
		<AlertCircle size={13} />{error}
		<button onclick={() => (error = '')} class="ml-auto hover:text-red-300">✕</button>
	</div>
{/if}

<TodayLoop bind:this={loop} today={data} />

<ReadyStrip />

<SourceHealthPills />

{#if loading}
	<div class="flex justify-center py-16">
		<div aria-label="Loading" role="status" class="h-10 w-10 animate-spin rounded-full border-2 border-primary/20 border-t-primary"></div>
	</div>
{:else if data}
	<div class="max-w-3xl space-y-8">
		<!-- What's new since last visit -->
		<div>
			<NewMatchesFeed
				highConfidence={data.new_matches.high_confidence}
				worthReviewing={data.new_matches.worth_reviewing}
				skipped={data.new_matches.skipped}
				total={data.new_matches.total}
				since={data.new_matches.since}
			/>
		</div>

		<hr class="border-border/60" />

		<!-- How am I doing this week -->
		<div>
			<WeekStats stats={data.week_stats} />
		</div>
	</div>
{/if}
