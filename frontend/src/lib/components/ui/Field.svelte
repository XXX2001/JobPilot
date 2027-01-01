<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Control {
		id: string;
		'aria-describedby': string | undefined;
		'aria-invalid': true | undefined;
	}
	interface Props {
		label: string;
		hint?: string;
		error?: string;
		/** The label is read by a screen reader only. */
		bare?: boolean;
		/** The id of the control, when something else needs it. */
		id?: string;
		/** The control: spread what is given on it, with class="field". */
		children: Snippet<[Control]>;
	}
	const own = $props.id();
	let { label, hint, error, bare = false, id = own, children }: Props = $props();
	const said = $derived(error || hint ? `${id}-said` : undefined);
</script>

<div class="flex min-w-0 flex-col gap-1.5">
	<label for={id} class={bare ? 'sr-only' : 'text-sm font-medium'}>{label}</label>
	{@render children({ id, 'aria-describedby': said, 'aria-invalid': error ? true : undefined })}
	{#if said}
		<p id={said} class="text-xs {error ? 'text-red-400' : 'text-muted-foreground'}">{error || hint}</p>
	{/if}
</div>
