<script lang="ts">
	import { onMount } from 'svelte';
	import { RefreshCw, Link2 } from 'lucide-svelte';
	import { Button, Card, Chip, Empty, Loading, Notice, PageHead, Row, Rows } from '$lib/components/ui';
	import { fetchUnlinked, linkMessage, type UnlinkedItem } from '$lib/api/gmail';
	import { dateTime, shortDate } from '$lib/utils/dates';
	import { errorText } from '$lib/utils/formModel';
	import LinkApplicationModal from '$lib/components/LinkApplicationModal.svelte';

	let items = $state<UnlinkedItem[]>([]);
	let loading = $state(true);
	let refreshing = $state(false);
	let error = $state<string | null>(null);
	let modalFor = $state<UnlinkedItem | null>(null);
	let modalOpen = $state(false);

	async function refresh() {
		if (items.length === 0) {
			loading = true;
		} else {
			refreshing = true;
		}
		error = null;
		try {
			items = await fetchUnlinked();
		} catch (e) {
			error = errorText(e);
		} finally {
			loading = false;
			refreshing = false;
		}
	}

	onMount(refresh);

	function openLink(msg: UnlinkedItem) {
		modalFor = msg;
		modalOpen = true;
	}

	async function handleLink(applicationId: number) {
		if (!modalFor) return;
		try {
			await linkMessage(applicationId, modalFor.id);
			modalFor = null;
			await refresh();
		} catch (e) {
			error = errorText(e);
			throw e;
		}
	}

	function categoryTone(cat: string | null): 'plain' | 'good' | 'bad' | 'info' {
		if (cat === 'rejection') return 'bad';
		if (cat === 'interview_invite' || cat === 'offer') return 'good';
		return cat === 'info_request' || cat === 'recruiter_outreach' ? 'info' : 'plain';
	}

	function categoryLabel(cat: string | null): string {
		if (!cat) return 'other';
		if (cat === 'ats_ack') return 'confirmation';
		return cat.replace(/_/g, ' ');
	}
</script>

<div class="page">
	<PageHead title="Inbox">
		<Button icon={RefreshCw} busy={refreshing} disabled={loading} onclick={refresh}>
			{refreshing ? 'Refreshing…' : 'Refresh'}
		</Button>
	</PageHead>

	{#if error}<Notice kind="bad">{error}</Notice>{/if}

	{#if loading}
		<Loading label="Loading messages" />
	{:else if items.length === 0 && error}
		<div><Button onclick={refresh}>Try again</Button></div>
	{:else if items.length === 0}
		<Card>
			<Empty title="No unlinked messages" text="Job mail that belongs to no application shows here." />
		</Card>
	{:else}
		<Card title="Unlinked messages">
			<Rows>
				{#each items as msg (msg.id)}
					<Row title={msg.subject ?? '(no subject)'} side={shortDate(msg.received_at)}>
						{#snippet sub()}
							<span class="flex flex-wrap items-center gap-x-2 gap-y-1">
								<Chip tone={categoryTone(msg.category)}>{categoryLabel(msg.category)}</Chip>
								<span class="min-w-0">{msg.from_address}</span>
							</span>
						{/snippet}
						{#snippet actions()}
							<Button icon={Link2} onclick={() => openLink(msg)}>Link to app…</Button>
						{/snippet}
						<div class="max-w-[72ch] space-y-1 [overflow-wrap:anywhere]">
							<p class="text-xs text-muted-foreground">
								{dateTime(msg.received_at)} · {msg.from_address}
							</p>
							{#if msg.snippet}<p class="text-sm">{msg.snippet}</p>{/if}
						</div>
					</Row>
				{/each}
			</Rows>
		</Card>
	{/if}
</div>

<LinkApplicationModal bind:open={modalOpen} onLink={handleLink} />
