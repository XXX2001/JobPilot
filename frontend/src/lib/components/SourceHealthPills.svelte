<!--
  SourceHealthPills: the state of each job source. A failing one is shown, the rest is folded.

  Reads GET /api/queue/source-health (in-memory tracker on the orchestrator).
  Renders one chip per source the user has scraped at least once since the
  process started.

  Polled lazily: refresh on mount + when `refreshKey` changes (e.g. when a
  scan completes). Stays silent when the tracker is empty (no scrapes yet).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Chip, Fold } from '$lib/components/ui';

	interface SourceHealth {
		source: string;
		status: 'healthy' | 'degraded' | 'down' | 'unknown';
		last_outcome: 'ok' | 'empty' | 'error' | null;
		last_attempt_at: string | null;
		last_success_at: string | null;
		consecutive_failures: number;
		last_error: string | null;
		last_job_count: number;
		total_attempts: number;
		total_jobs: number;
		history: ('ok' | 'empty' | 'error')[];
	}

	let { refreshKey = 0 }: { refreshKey?: number } = $props();

	let sources = $state<SourceHealth[]>([]);

	async function load() {
		try {
			const data = await apiFetch<{ sources: SourceHealth[] }>(
				'/api/queue/source-health'
			);
			sources = data.sources ?? [];
		} catch {
			// Endpoint may be 503 in dev — silently ignore.
		}
	}

	onMount(load);

	// Refresh whenever the parent bumps refreshKey (e.g. after a scan).
	$effect(() => {
		// touch refreshKey
		refreshKey;
		load();
	});

	const TONES = { healthy: 'good', degraded: 'warn', down: 'bad', unknown: 'plain' } as const;
	const WORDS = { healthy: 'works', degraded: 'fails at times', down: 'fails', unknown: 'not known' };
	const broken = $derived(sources.filter((s) => s.status === 'degraded' || s.status === 'down'));

	function shortName(s: string): string {
		// "welcome_to_the_jungle" → "WTTJ"; "google_jobs" → "Google Jobs"; otherwise titlecase.
		if (s === 'welcome_to_the_jungle') return 'WTTJ';
		if (s === 'google_jobs') return 'Google Jobs';
		return s.charAt(0).toUpperCase() + s.slice(1);
	}

	function tooltipFor(s: SourceHealth): string {
		const parts: string[] = [];
		parts.push(`Last: ${s.last_outcome ?? 'never'} (${s.last_job_count} jobs)`);
		if (s.consecutive_failures > 0) {
			parts.push(`${s.consecutive_failures} consecutive failure${s.consecutive_failures > 1 ? 's' : ''}`);
		}
		if (s.last_error) {
			parts.push(`Error: ${s.last_error}`);
		}
		if (s.total_attempts > 0) {
			parts.push(`${s.total_jobs} jobs across ${s.total_attempts} attempts`);
		}
		return parts.join(' · ');
	}
</script>

{#snippet chips(list: SourceHealth[])}
	<div class="flex flex-wrap items-center gap-2">
		{#each list as src (src.source)}
			<span title={tooltipFor(src)}>
				<Chip tone={TONES[src.status]}>
					{shortName(src.source)} {WORDS[src.status]}{#if src.last_job_count > 0}, {src.last_job_count} jobs{/if}
				</Chip>
			</span>
		{/each}
	</div>
{/snippet}

{#if sources.length > 0}
	<div class="flex min-w-0 flex-col items-start gap-1">
		{#if broken.length}{@render chips(broken)}{/if}
		<Fold label="Sources" count={sources.length}>
			{@render chips(sources)}
			{#each sources.filter((s) => s.last_error) as src (src.source)}
				<p class="mt-2 text-muted-foreground">{shortName(src.source)}: {src.last_error}</p>
			{/each}
		</Fold>
	</div>
{/if}
