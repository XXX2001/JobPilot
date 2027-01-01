<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import KanbanBoard from '$lib/components/KanbanBoard.svelte';
	import SentList from '$lib/components/SentList.svelte';
	import { RefreshCw } from 'lucide-svelte';
	import { Button, Empty, Lead, Loading, Notice, PageHead, Tabs } from '$lib/components/ui';
	import type { Application, ApplicationEvent } from '$lib/types/api';
	import { stateOf } from '$lib/utils/trackerColumns';
	import { sentCounts } from '$lib/utils/sentList';
	import { errorText } from '$lib/utils/formModel';

	let applications = $state<Application[]>([]);
	let followUpApplications = $state<Application[]>([]);
	let loading = $state(true);
	let error = $state('');
	let activeTab = $state<'sent' | 'all' | 'follow_up'>('sent');

	const counts = $derived(sentCounts(applications));
	const many = (n: number, one: string, more: string) => `${n} ${n === 1 ? one : more}`;
	const lead = $derived.by(() => {
		const { today, week, all } = counts;
		if (!all) return 'No application is recorded as sent.';
		if (today) return `${many(today, 'application', 'applications')} sent today.`;
		if (week) return `${many(week, 'application', 'applications')} sent in the last 7 days.`;
		return 'No application sent in the last 7 days.';
	});
	/** Each number once: a total that the sentence above already says is left out. */
	const then = $derived.by(() => {
		const { today, week, all, replies } = counts;
		const parts: string[] = [];
		if (today && week > today) parts.push(`${week} in the last 7 days.`);
		if (all > (today ? Math.max(week, today) : week)) parts.push(`${all} in all.`);
		if (all) parts.push(replies ? `${many(replies, 'reply', 'replies')}.` : 'No reply yet.');
		return parts.join(' ');
	});

	/** Every application: an old one can still wait for "Sent" or "Not sent". */
	async function loadAll(): Promise<Application[]> {
		const all = new Map<number, Application>();
		for (let skip = 0; ; skip += 200) {
			const page = await apiFetch<{ applications: Application[]; total: number }>(
				`/api/applications?limit=200&skip=${skip}`
			);
			for (const application of page.applications ?? []) all.set(application.id, application);
			if (!page.applications?.length || skip + 200 >= page.total) return [...all.values()];
		}
	}

	async function load() {
		loading = true;
		error = '';
		try {
			const [allData, fuData] = await Promise.all([
				loadAll(),
				apiFetch<{ applications: Application[]; total: number }>(
					'/api/applications?needs_follow_up=true'
				)
			]);
			applications = allData;
			followUpApplications = fuData.applications ?? [];
		} catch (e) {
			error = errorText(e);
		} finally {
			loading = false;
		}
	}

	/** The owner said "Sent" or "Not sent". */
	function resolved(updated: Application) {
		const merge = (a: Application) => (a.id === updated.id ? { ...a, ...updated } : a);
		applications = applications.map(merge);
		followUpApplications = followUpApplications.map(merge);
	}

	const handleResolved = (e: CustomEvent<{ application: Application }>) =>
		resolved(e.detail.application);

	async function postEvent(id: number, event_type: string, details?: string) {
		const event = await apiFetch<ApplicationEvent>(`/api/applications/${id}/events`, {
			method: 'POST',
			body: JSON.stringify({ event_type, details })
		});
		const add = (a: Application) =>
			a.id === id ? { ...a, events: [...(a.events ?? []), event] } : a;
		applications = applications.map(add);
		followUpApplications = followUpApplications.map(add);
	}

	async function handleUpdate(e: CustomEvent<{ id: number; status: string }>) {
		const { id, status: wanted } = e.detail;
		const before = applications.find((a) => a.id === id);
		// "Heard back" is an event on an applied row; `applied` after it takes it back.
		const status = wanted === 'heard_back' ? 'applied' : wanted;
		const event =
			wanted === 'heard_back' || (wanted === 'applied' && before && stateOf(before) === 'heard_back')
				? wanted
				: null;
		// Optimistic update
		applications = applications.map((a) =>
			a.id === id ? { ...a, status } : a
		);
		try {
			if (before?.status !== status) {
				// The answer holds the time and the proof that the server set.
				resolved(
					await apiFetch<Application>(`/api/applications/${id}`, {
						method: 'PATCH',
						body: JSON.stringify({ status })
					})
				);
			}
			if (event) await postEvent(id, event);
		} catch (err) {
			error = errorText(err);
			load(); // revert by reloading
		}
	}

	async function handleAddEvent(e: CustomEvent<{ id: number; event_type: string; details?: string }>) {
		const { id, event_type, details } = e.detail;
		try {
			if (event_type === 'heard_back') {
				await handleUpdate(new CustomEvent('update', { detail: { id, status: event_type } }));
				return;
			}
			await postEvent(id, event_type, details);
			// The employer's answer also moves the card.
			if (['interview', 'offer', 'rejected'].includes(event_type)) {
				await handleUpdate(new CustomEvent('update', { detail: { id, status: event_type } }));
			}
			// If a follow_up event was logged, refresh follow-up list so the count badge updates.
			if (event_type === 'follow_up') {
				load();
			}
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(load);
</script>

<div class="page">
	<PageHead title="Tracker">
		<Button href="/api/applications/export?format=csv" download>Export CSV</Button>
		<Button icon={RefreshCw} busy={loading} onclick={load}>Refresh</Button>
	</PageHead>

	{#if error}<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>{/if}

	{#if !loading && (!error || applications.length)}
		<Lead {then}>{lead}</Lead>
	{/if}

	<Tabs
		label="Lists"
		current={activeTab}
		onpick={(id) => (activeTab = id)}
		items={[
			{ id: 'sent', label: 'Sent' },
			{ id: 'all', label: 'All Applications' },
			{ id: 'follow_up', label: 'Needs follow-up', count: followUpApplications.length }
		]}
	/>

	{#if loading}
		<Loading label="Loading applications" rows={5} />
	{:else if activeTab === 'sent'}
		{#if !error || applications.length}
			<SentList {applications} onresolved={resolved} onboard={() => (activeTab = 'all')} />
		{/if}
	{:else if activeTab === 'all'}
		{#if applications.length === 0}
			<Empty title="No application yet." text="A job that is prepared or applied to shows here.">
				<Button href="/queue">Go to Jobs</Button>
			</Empty>
		{:else}
			<KanbanBoard
				{applications}
				on:update={handleUpdate}
				on:addEvent={handleAddEvent}
				on:resolved={handleResolved}
			/>
		{/if}
	{:else if followUpApplications.length === 0}
		<Empty title="No application is waiting for a follow-up." />
	{:else}
		<KanbanBoard
			applications={followUpApplications}
			on:update={handleUpdate}
			on:addEvent={handleAddEvent}
			on:resolved={handleResolved}
		/>
	{/if}
</div>
