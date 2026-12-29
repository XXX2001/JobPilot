<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { callsText, count, duration, price, tokensRead, type ModelUse, type UseTotal } from '$lib/utils/modelUse';

	let use = $state<ModelUse | null>(null);
	let failed = $state(false);
	async function load() {
		try {
			use = await apiFetch<ModelUse>('/api/usage?days=7&recent=0');
			failed = false;
		} catch {
			failed = true;
		}
	}
	onMount(load);
</script>

{#snippet rows(title: string, items: UseTotal[])}
	<table class="w-full text-sm">
		<thead class="text-left text-xs text-muted-foreground">
			<tr><th class="py-1 pr-3 font-medium">{title}</th><th class="py-1 pr-3 font-medium">Calls</th><th class="py-1 pr-3 font-medium">Tokens read</th><th class="py-1 pr-3 font-medium">Written</th><th class="py-1 pr-3 font-medium">Time</th><th class="py-1 font-medium">List price</th></tr>
		</thead>
		<tbody>
			{#each items as item}
				<tr class="border-t border-border/40"><td class="py-1 pr-3">{item.name}</td><td class="py-1 pr-3">{callsText(item)}</td><td class="py-1 pr-3">{count(tokensRead(item))}</td><td class="py-1 pr-3">{count(item.output_tokens)}</td><td class="py-1 pr-3">{duration(item.seconds)}</td><td class="py-1">{price(item.cost_usd)}</td></tr>
			{/each}
		</tbody>
	</table>
{/snippet}

<div class="bg-card/40 border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm space-y-4">
	<div class="flex items-start justify-between gap-4">
		<div class="space-y-1">
			<h2 class="text-xl font-semibold font-heading">Model use</h2>
			<p class="text-sm text-muted-foreground">Every call JobPilot makes to a model, counted by what it was for. The price is Claude's list price for the same tokens: a Claude plan is not billed per call. Days are UTC days.</p>
		</div>
		<button type="button" onclick={load} class="shrink-0 rounded-lg border border-border/60 px-3 py-1.5 text-sm hover:bg-accent">Refresh</button>
	</div>
	{#if failed}
		<p role="alert" class="text-sm">The record of model calls could not be read.</p>
	{:else if use === null}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if !use.by_day.length}
		<p class="text-sm text-muted-foreground">No model call has been recorded yet.</p>
	{:else}
		<p class="text-sm">Today: {callsText(use.today)} calls, {count(tokensRead(use.today))} tokens read, {count(use.today.output_tokens)} written, {duration(use.today.seconds)}, {price(use.today.cost_usd)} at list price.</p>
		{#if use.by_purpose.length}{@render rows('Today, by purpose', use.by_purpose)}{/if}
		{@render rows('Last 7 days', use.by_day)}
	{/if}
</div>
