<script lang="ts">
	import { onMount } from 'svelte';
	import { Button, Card, Fold, Loading, Notice } from '$lib/components/ui';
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
	<!-- The keyboard scrolls it. -->
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<div class="overflow-x-auto" role="region" aria-label={title} tabindex="0">
		<table class="w-full whitespace-nowrap text-sm">
			<thead class="text-left text-xs text-muted-foreground">
				<tr><th class="py-1.5 pr-4 font-medium">{title}</th><th class="py-1.5 pr-4 font-medium">Calls</th><th class="py-1.5 pr-4 font-medium">Tokens read</th><th class="py-1.5 pr-4 font-medium">Written</th><th class="py-1.5 pr-4 font-medium">Time</th><th class="py-1.5 font-medium">List price</th></tr>
			</thead>
			<tbody>
				{#each items as item}
					<tr><td class="py-1.5 pr-4">{item.name}</td><td class="py-1.5 pr-4">{callsText(item)}</td><td class="py-1.5 pr-4">{count(tokensRead(item))}</td><td class="py-1.5 pr-4">{count(item.output_tokens)}</td><td class="py-1.5 pr-4">{duration(item.seconds)}</td><td class="py-1.5">{price(item.cost_usd)}</td></tr>
				{/each}
			</tbody>
		</table>
	</div>
{/snippet}

<Card title="Model use">
	{#snippet actions()}<Button onclick={load}>Refresh</Button>{/snippet}
	{#if failed}
		<Notice kind="bad">The record of model calls could not be read.</Notice>
	{:else if use === null}
		<Loading rows={1} />
	{:else if !use.by_day.length}
		<p class="text-sm text-muted-foreground">No model call has been recorded yet.</p>
	{:else}
		<p class="text-sm">Today: {callsText(use.today)} calls, {count(tokensRead(use.today))} tokens read, {count(use.today.output_tokens)} written, {duration(use.today.seconds)}, {price(use.today.cost_usd)} at list price.</p>
		<Fold label="By purpose and by day">
			{#if use.by_purpose.length}{@render rows('Today, by purpose', use.by_purpose)}{/if}
			<div class="mt-3">{@render rows('Last 7 days', use.by_day)}</div>
			<p class="mt-3 max-w-[72ch] text-xs text-muted-foreground">Every call JobPilot makes to a model, counted by what it was for. The price is Claude's list price for the same tokens: a Claude plan is not billed per call. Days are UTC days.</p>
		</Fold>
	{/if}
</Card>
