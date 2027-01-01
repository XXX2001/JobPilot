<script lang="ts">
	import { Plus, X } from 'lucide-svelte';

	interface Props {
		id: string;
		label: string;
		/** A quiet line under the words. */
		hint?: string;
		error?: string;
		chips: string[];
		draft: string;
		placeholder?: string;
		suggestions?: string[];
		/** Enter in the field. */
		onadd: () => void;
		onremove: (chip: string) => void;
		onpick?: (suggestion: string) => void;
		oninput?: () => void;
	}
	let {
		id,
		label,
		hint,
		error,
		chips,
		draft = $bindable(),
		placeholder,
		suggestions = [],
		onadd,
		onremove,
		onpick,
		oninput
	}: Props = $props();
</script>

<div class="flex min-w-0 flex-col gap-1.5">
	<label for={id} class="text-sm font-medium">{label}</label>
	{#if chips.length}
		<ul class="flex flex-wrap gap-2" aria-label={label}>
			{#each chips as chip (chip)}
				<li class="inline-flex min-h-11 max-w-full items-center rounded-pill bg-press pl-4 text-sm">
					<span class="min-w-0 [overflow-wrap:anywhere]">{chip}</span>
					<button
						type="button"
						aria-label={`Remove ${chip}`}
						onclick={() => onremove(chip)}
						class="grid h-11 w-11 flex-none place-items-center rounded-full text-muted-foreground hover:text-foreground"
					>
						<X size={15} aria-hidden="true" />
					</button>
				</li>
			{/each}
		</ul>
	{/if}
	<input
		{id}
		type="text"
		class="field"
		bind:value={draft}
		{placeholder}
		{oninput}
		aria-describedby={hint ? `${id}-help` : undefined}
		onkeydown={(e) => {
			if (e.key === 'Enter') {
				e.preventDefault();
				onadd();
			}
		}}
	/>
	{#if hint}<p id={`${id}-help`} class="text-xs text-muted-foreground">{hint}</p>{/if}
	{#if error}<p role="alert" class="text-sm text-red-400">{error}</p>{/if}
	{#if suggestions.length}
		<div class="flex flex-wrap gap-1.5">
			{#each suggestions as suggestion (suggestion)}
				<button
					type="button"
					onclick={() => onpick?.(suggestion)}
					class="inline-flex min-h-11 items-center gap-1.5 rounded-pill px-3 text-sm text-muted-foreground transition-colors hover:bg-press hover:text-foreground"
				><Plus size={14} aria-hidden="true" />{suggestion}</button>
			{/each}
		</div>
	{/if}
</div>
