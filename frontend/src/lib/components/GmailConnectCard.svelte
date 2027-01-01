<script lang="ts">
	import { errorText } from '$lib/utils/formModel';
	import { dateTime } from '$lib/utils/dates';
	import { onMount } from 'svelte';
	import { Mail, RefreshCw, Unplug } from 'lucide-svelte';
	import { Button, Card, Chip, Loading, Notice } from '$lib/components/ui';
	import {
		disconnect,
		fetchGmailStatus,
		forceSync,
		type GmailStatus
	} from '$lib/api/gmail';
	import { apiUrl } from '$lib/api';

	let status = $state<GmailStatus | null>(null);
	let busy = $state(false);
	let error = $state<string | null>(null);
	let loading = $state(true);

	async function refresh() {
		error = null;
		try {
			status = await fetchGmailStatus();
		} catch (e) {
			error = errorText(e);
		} finally {
			loading = false;
		}
	}

	onMount(refresh);

	function connect() {
		window.location.href = apiUrl('/api/gmail/oauth/start');
	}

	async function doDisconnect() {
		if (!status?.email_address) return;
		if (!confirm(`Disconnect ${status.email_address}?`)) return;
		busy = true;
		error = null;
		try {
			await disconnect(status.email_address);
			await refresh();
		} catch (e) {
			error = errorText(e);
		} finally {
			busy = false;
		}
	}

	async function doSync() {
		busy = true;
		error = null;
		try {
			const { synced } = await forceSync();
			alert(`Synced ${synced} new message(s)`);
			await refresh();
		} catch (e) {
			error = errorText(e);
		} finally {
			busy = false;
		}
	}
</script>

<Card title="Gmail">
	{#snippet actions()}
		{#if !loading}
			<Chip tone={status?.connected ? 'good' : 'plain'}>
				{status?.connected ? 'Connected' : 'Not connected'}
			</Chip>
		{/if}
	{/snippet}

	{#if error}<Notice kind="bad">{error}</Notice>{/if}

	{#if loading}
		<Loading label="Loading Gmail status" rows={2} />
	{:else if status?.connected}
		<div class="[overflow-wrap:anywhere]">
			<p class="text-sm">
				<span class="text-muted-foreground">Account</span>
				<strong class="font-medium">{status.email_address}</strong>
			</p>
			<p class="text-xs text-muted-foreground">
				{status.message_count} message{status.message_count === 1 ? '' : 's'} cached{#if status.last_synced_at}
					· Last sync: {dateTime(status.last_synced_at)}{/if}
			</p>
		</div>
		<div class="flex flex-wrap gap-2">
			<Button icon={RefreshCw} {busy} onclick={doSync}>{busy ? 'Syncing...' : 'Sync now'}</Button>
			<Button kind="danger" icon={Unplug} disabled={busy} onclick={doDisconnect}>Disconnect</Button>
		</div>
	{:else}
		<p class="max-w-[72ch] text-sm text-muted-foreground">
			Shows employers' mail beside your applications. Read-only access
			(<code class="[overflow-wrap:anywhere]">gmail.readonly</code> scope). Refresh tokens are encrypted
			at rest.
		</p>
		<div><Button icon={Mail} onclick={connect}>Connect Gmail</Button></div>
	{/if}
</Card>
