<script lang="ts">
	import { onMount } from 'svelte';
	import { Card, Notice } from '$lib/components/ui';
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

<Card title="Replies in the JobPilot Chrome" sub="Employers' answers without the Gmail connection.">
	{#snippet actions()}
		{#if status}
			<button
				type="button"
				role="switch"
				aria-checked={status.on}
				aria-label="Read employers' replies in the JobPilot Chrome mailbox"
				data-testid="mailbox-tracking-switch"
				disabled={busy}
				onclick={toggle}
				class="grid min-h-11 w-14 flex-none place-items-center disabled:opacity-50"
			>
				<span
					class="inline-flex h-7 w-12 items-center rounded-full transition-colors {status.on
						? 'bg-primary'
						: 'bg-muted-foreground/30'}"
				>
					<span
						class="inline-block h-6 w-6 rounded-full bg-white shadow transition-transform {status.on
							? 'translate-x-[22px]'
							: 'translate-x-0.5'}"
					></span>
				</span>
			</button>
		{/if}
	{/snippet}

	{#if error}<Notice kind="bad">{error}</Notice>{/if}

	{#if status}
		<p class="max-w-[72ch] text-sm text-muted-foreground" data-testid="mailbox-tracking-reads">
			{status.reads}
		</p>
		{#if status.on}
			<div class="space-y-1 text-xs text-muted-foreground" data-testid="mailbox-tracking-state">
				{#if status.idle}
					<p>Idle: the Gmail connection above is used instead.</p>
				{:else if status.problem}
					<p class="font-medium text-amber-400">{status.problem}</p>
				{:else if status.last_read_at}
					<p>Last read: {when(status.last_read_at)}</p>
				{:else}
					<p>
						Not read yet. The first read comes within {status.interval_minutes} minutes, when
						an application is open and no form is being filled.
					</p>
				{/if}
				{#if status.note && !status.idle}
					<p class="font-medium text-amber-400">{status.note}</p>
				{/if}
			</div>
		{/if}
	{/if}
</Card>
