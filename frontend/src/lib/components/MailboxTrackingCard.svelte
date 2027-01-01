<script lang="ts">
	import { onMount } from 'svelte';
	import { Card, Fold, Notice } from '$lib/components/ui';
	import Switch from '$lib/components/settings/Switch.svelte';
	import { dateTime } from '$lib/utils/dates';
	import { errorText } from '$lib/utils/formModel';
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
			error = errorText(e);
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
			error = errorText(e);
		} finally {
			busy = false;
		}
	}
</script>

<Card
	title="Replies in the JobPilot Chrome"
	sub={status
		? `Reads the list of your mail at most every ${status.interval_minutes} minutes, opens no mail.`
		: undefined}
>
	{#snippet actions()}
		{#if status}
			<Switch
				on={status.on}
				aria-label="Read employers' replies in the JobPilot Chrome mailbox"
				data-testid="mailbox-tracking-switch"
				disabled={busy}
				onclick={toggle}
			/>
		{/if}
	{/snippet}

	{#if error}<Notice kind="bad">{error}</Notice>{/if}

	{#if status}
		{#if status.on}
			<div class="space-y-1 text-xs text-muted-foreground" data-testid="mailbox-tracking-state">
				{#if status.idle}
					<p>Idle: the Gmail connection above is used instead.</p>
				{:else if status.problem}
					<p class="font-medium text-amber-400">{status.problem}</p>
				{:else if status.last_read_at}
					<p>Last read: {dateTime(status.last_read_at)}</p>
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
		<Fold label="What it reads">
			<p class="max-w-[72ch] text-muted-foreground" data-testid="mailbox-tracking-reads">{status.reads}</p>
		</Fold>
	{/if}
</Card>
