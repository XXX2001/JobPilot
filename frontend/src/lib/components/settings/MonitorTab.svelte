<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Pause, Play, RefreshCw } from 'lucide-svelte';
	import { Button, Card, Chip, Fold, Loading, Row, Rows } from '$lib/components/ui';

	interface MonitorSource {
		id: number;
		name: string;
		adapter: string;
		enabled: boolean;
		interval_s: number;
		last_scraped_at: string | null;
		next_poll_at: string | null;
		fail_count: number;
		last_error: string | null;
		jobs_seen: number;
		median_lag_s: number | null;
	}

	interface MonitorStatus {
		enabled: boolean;
		sources: MonitorSource[];
	}

	let { error = $bindable('') }: { error: string } = $props();

	let status = $state<MonitorStatus | null>(null);
	let loading = $state(true);
	let busy = $state<Record<number, boolean>>({});
	let refetching = $state(false);
	let refetchNote = $state('');

	async function load() {
		try {
			status = await apiFetch<MonitorStatus>('/api/monitor/status');
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to load monitor status';
		} finally {
			loading = false;
		}
	}

	async function toggle(source: MonitorSource) {
		busy[source.id] = true;
		try {
			const action = source.enabled ? 'pause' : 'resume';
			const updated = await apiFetch<MonitorSource>(
				`/api/monitor/sources/${source.id}/${action}`,
				{ method: 'POST' }
			);
			if (status) {
				status.sources = status.sources.map((s) => (s.id === updated.id ? updated : s));
			}
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to update the source';
		} finally {
			busy[source.id] = false;
		}
	}

	async function refetch() {
		refetching = true;
		refetchNote = '';
		try {
			const { sources } = await apiFetch<{ sources: number }>('/api/monitor/refetch', {
				method: 'POST'
			});
			refetchNote = status?.enabled
				? `${sources} sources will be downloaded again within a minute.`
				: `${sources} sources will be downloaded again once polling is on.`;
			await load();
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to request the download';
		} finally {
			refetching = false;
		}
	}

	function duration(seconds: number | null): string {
		if (seconds === null) return '—';
		if (seconds < 90) return `${Math.round(seconds)} s`;
		if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
		if (seconds < 172800) return `${Math.round(seconds / 3600)} h`;
		return `${Math.round(seconds / 86400)} d`;
	}

	function time(iso: string | null): string {
		return iso ? new Date(iso).toLocaleString() : '—';
	}

	onMount(load);
</script>

{#if loading}
	<Card title="Monitor"><Loading rows={3} /></Card>
{:else if status}
	<Card title="Monitor">
		{#snippet actions()}<Button icon={RefreshCw} onclick={load} aria-label="Refresh monitor status" />{/snippet}
		<p class="text-sm text-muted-foreground">
			Sources polled on their own interval. Polling is
			<span class="font-semibold {status.enabled ? 'text-green-400' : 'text-amber-400'}">{status.enabled ? 'on' : 'off (set MONITOR_ENABLED=true in .env)'}</span>.
		</p>

		{#if status.sources.length === 0}
			<p class="text-sm text-muted-foreground">No monitor source yet. Import a watchlist with <code>scripts/import_watchlist.py</code>.</p>
		{:else}
			<Fold label="Sources" count={status.sources.length}>
				<Rows>
					{#each status.sources as source (source.id)}
						<Row title={source.name} sub={`${source.adapter}, every ${duration(source.interval_s)}${source.enabled ? '' : ', paused'}`}>
							{#snippet side()}
								{#if source.fail_count > 0 || source.last_error}<Chip tone="warn">{source.fail_count} failed</Chip>{:else}<Chip tone="good">ok</Chip>{/if}
							{/snippet}
							{#snippet actions()}
								<Button icon={source.enabled ? Pause : Play} onclick={() => toggle(source)} disabled={busy[source.id]} aria-label="{source.enabled ? 'Pause' : 'Resume'} {source.name}" />
							{/snippet}
							<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
								<dt class="text-muted-foreground">Last poll</dt><dd>{time(source.last_scraped_at)}</dd>
								<dt class="text-muted-foreground">Next poll</dt><dd>{source.enabled ? time(source.next_poll_at) : 'paused'}</dd>
								<dt class="text-muted-foreground">Jobs</dt><dd>{source.jobs_seen}</dd>
								<dt class="text-muted-foreground">Median lag</dt><dd>{duration(source.median_lag_s)}</dd>
								{#if source.fail_count > 0 || source.last_error}<dt class="text-muted-foreground">Health</dt><dd class="text-amber-400 [overflow-wrap:anywhere]">{source.last_error ?? 'unknown error'}</dd>{/if}
							</dl>
						</Row>
					{/each}
				</Rows>
			</Fold>
			<div class="flex flex-wrap items-center gap-3">
				<Button onclick={refetch} disabled={refetching}>Refetch job descriptions</Button>
				<p role="status" class="min-w-0 flex-[1_1_240px] text-xs text-muted-foreground">
					{refetchNote || 'Downloads every posting again and updates the scores of incomplete ones.'}
				</p>
			</div>
		{/if}
	</Card>
{/if}
