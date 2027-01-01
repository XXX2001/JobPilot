<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { apiFetch } from '$lib/api';
	import { messages } from '$lib/stores/websocket';
	import { addNewMatch } from '$lib/utils/newMatch';
	import type { NewMatchMsg } from '$lib/types/ws';
	import { RefreshCw, Bell } from 'lucide-svelte';
	import TodayLoop from '$lib/components/TodayLoop.svelte';
	import WeekStats from '$lib/components/WeekStats.svelte';
	import SourceHealthPills from '$lib/components/SourceHealthPills.svelte';
	import ReadyStrip from '$lib/components/ReadyStrip.svelte';
	import { Button, Loading, Notice, PageHead } from '$lib/components/ui';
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

<div class="page">
	<PageHead title="Today">
		{#if notifyPermission === 'default'}
			<Button icon={Bell} onclick={enableNotifications}>Notify me</Button>
		{/if}
		<Button icon={RefreshCw} busy={refreshing} disabled={loading} onclick={refresh}>
			{refreshing ? 'Refreshing…' : 'Refresh'}
		</Button>
	</PageHead>

	{#if error}
		<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>
	{/if}

	<TodayLoop bind:this={loop} today={data}>
		<div class="flex min-w-0 flex-wrap items-start gap-x-6 gap-y-1">
			<ReadyStrip />
			<SourceHealthPills />
		</div>
	</TodayLoop>

	{#if loading}
		<Loading rows={3} />
	{:else if data}
		<WeekStats stats={data.week_stats} />
	{/if}
</div>
