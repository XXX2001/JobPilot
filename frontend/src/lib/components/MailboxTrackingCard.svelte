<script lang="ts">
	import { onMount } from 'svelte';
	import { AlertCircle, Inbox } from 'lucide-svelte';
	import {
		fetchMailboxTracking,
		setMailboxTracking,
		type MailboxTracking
	} from '$lib/api/gmail';

	let status = $state<MailboxTracking | null>(null);
	let busy = $state(false);
	let error = $state<string | null>(null);

	async function refresh() {
		error = null;
		try {
			status = await fetchMailboxTracking();
		} catch (e) {
			error = (e as Error).message;
		}
	}

	onMount(refresh);

	async function toggle() {
		if (!status) return;
		busy = true;
		error = null;
		try {
			status = await setMailboxTracking(!status.on);
		} catch (e) {
			error = (e as Error).message;
		} finally {
			busy = false;
		}
	}

	// The server keeps UTC times without a zone.
	function when(value: string): string {
		return new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z').toLocaleString();
	}
</script>

<div class="bg-card/40 border border-border/50 rounded-2xl p-6 md:p-8 shadow-sm space-y-5">
	<div class="flex items-start justify-between gap-4">
		<div class="flex items-center gap-3">
			<div class="w-10 h-10 rounded-lg bg-primary/10 text-primary flex items-center justify-center flex-shrink-0">
				<Inbox size={20} />
			</div>
			<div>
				<h2 class="text-xl font-semibold font-heading">Replies in the JobPilot Chrome</h2>
				<p class="text-xs text-muted-foreground mt-0.5">
					Notice employers' answers without the Gmail connection.
				</p>
			</div>
		</div>
		{#if status}
			<button
				type="button"
				role="switch"
				aria-checked={status.on}
				aria-label="Read employers' replies in the JobPilot Chrome mailbox"
				data-testid="mailbox-tracking-switch"
				disabled={busy}
				onclick={toggle}
				class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors disabled:opacity-50 {status.on
					? 'bg-primary'
					: 'bg-muted'}"
			>
				<span
					class="inline-block h-5 w-5 rounded-full bg-background shadow transition-transform {status.on
						? 'translate-x-5'
						: 'translate-x-0.5'}"
				></span>
			</button>
		{/if}
	</div>

	{#if error}
		<div class="flex items-center gap-3 text-sm text-red-400 bg-red-500/10 border border-red-500/20 rounded-xl px-4 py-3">
			<AlertCircle size={16} class="flex-shrink-0" />
			<span class="flex-1 font-medium">{error}</span>
		</div>
	{/if}

	{#if status}
		<div class="bg-background/40 border border-border/40 rounded-xl p-4 space-y-3">
			<p class="text-sm text-muted-foreground leading-relaxed" data-testid="mailbox-tracking-reads">
				{status.reads}
			</p>
		</div>
		{#if status.on}
			<div class="text-xs text-muted-foreground space-y-1" data-testid="mailbox-tracking-state">
				{#if status.idle}
					<p>Idle: the Gmail connection above is used instead.</p>
				{:else if status.problem}
					<p class="text-amber-400 font-medium">{status.problem}</p>
				{:else if status.last_read_at}
					<p>Last read: {when(status.last_read_at)}</p>
				{:else}
					<p>
						Not read yet. The first read comes within {status.interval_minutes} minutes, when
						an application is open and no form is being filled.
					</p>
				{/if}
				{#if status.note && !status.idle}
					<p class="text-amber-400 font-medium">{status.note}</p>
				{/if}
			</div>
		{/if}
	{/if}
</div>
