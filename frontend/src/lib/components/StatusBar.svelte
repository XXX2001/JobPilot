<script lang="ts">
	import { X } from 'lucide-svelte';
	import { loginPrompt, messages, wsStatus } from '$lib/stores/websocket';
	import type { StatusMsg } from '$lib/types/ws';
	import { Progress } from '$lib/components/ui';

	/** An end is said for this long. A failure stays until it is put away. */
	const END_MS = 8000;
	/** A short break of the connection is not worth a word. */
	const BREAK_MS = 5000;

	const last = $derived($messages.findLast((m) => m?.type === 'status') as StatusMsg | undefined);
	let away = $state.raw<StatusMsg | null>(null);
	const said = $derived(last === away ? undefined : last);
	const running = $derived(said !== undefined && said.progress >= 0 && said.progress < 1);

	$effect(() => {
		if (!said || said.progress < 1) return;
		const end = said;
		const timer = setTimeout(() => (away = end), END_MS);
		return () => clearTimeout(timer);
	});

	let offline = $state(false);
	$effect(() => {
		if ($wsStatus === 'connected') {
			offline = false;
			return;
		}
		const timer = setTimeout(() => (offline = true), BREAK_MS);
		return () => clearTimeout(timer);
	});
</script>

<!-- Nothing to say: no bar. On a wide screen the side bar says that the connection is gone. -->
<div role="status" class="flex flex-none flex-col md:max-w-[1228px] md:pl-6 md:pr-9">
	{#if $loginPrompt}
		<p class="mx-4 mb-3 mt-2 rounded-[18px] bg-popover px-[18px] py-3 text-sm text-amber-400 md:mx-0">
			Waiting for manual login: {$loginPrompt.site}
		</p>
	{:else if said}
		<div class="mx-4 mb-3 mt-2 flex min-h-12 items-center gap-3 rounded-[18px] bg-popover pl-[18px] pr-1 text-sm md:mx-0">
			<span class="line-clamp-2 min-w-0 flex-1 py-1.5 [overflow-wrap:anywhere] {said.progress < 0 ? 'text-red-400' : ''}">
				{said.message}
			</span>
			{#if running && said.progress > 0}
				<div class="w-20 flex-none md:w-40"><Progress label="Progress" value={said.progress} /></div>
				<span class="flex-none text-xs tabular-nums text-muted-foreground">{Math.round(said.progress * 100)}%</span>
			{/if}
			<button
				type="button"
				onclick={() => (away = said)}
				aria-label="Hide this message"
				class="grid h-11 w-11 flex-none place-items-center rounded-full text-muted-foreground hover:text-foreground"
			>
				<X size={17} aria-hidden="true" />
			</button>
		</div>
	{:else if offline}
		<p class="mx-4 mb-3 mt-2 rounded-[18px] bg-popover px-[18px] py-3 text-sm md:hidden">
			{$wsStatus === 'reconnecting' ? 'Reconnecting…' : 'Offline'}
		</p>
	{/if}
</div>
