<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import KanbanBoard from '$lib/components/KanbanBoard.svelte';
	import SentList from '$lib/components/SentList.svelte';
	import { AlertCircle, RefreshCw } from 'lucide-svelte';
	import type { Application, ApplicationEvent } from '$lib/types/api';
	import { stateOf } from '$lib/utils/trackerColumns';
	import FloatingEmoji from '$lib/components/FloatingEmoji.svelte';
	import EasterEggToast from '$lib/components/EasterEggToast.svelte';
	import { errorText } from '$lib/utils/formModel';
	import { getEmptyState, getRejectionMilestone } from '$lib/utils/easterEggs';

	let applications = $state<Application[]>([]);
	let followUpApplications = $state<Application[]>([]);
	let loading = $state(true);
	let error = $state('');
	let activeTab = $state<'sent' | 'all' | 'follow_up'>('sent');

	const appEmptyMessage = $derived(applications.length === 0 ? getEmptyState('applications') : '');
	let milestoneToast = $state<{ message: string; emoji: string; isSpecial: boolean } | null>(null);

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
			// Check rejection milestone
			if (status === 'rejected') {
				const rejectedCount = applications.filter((a) => a.status === 'rejected').length;
				const milestone = getRejectionMilestone(rejectedCount);
				if (milestone) {
					milestoneToast = milestone;
				}
			}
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

{#if milestoneToast}
	<EasterEggToast
		message={milestoneToast.message}
		emoji={milestoneToast.emoji}
		type={milestoneToast.isSpecial ? 'celebration' : 'milestone'}
		onclose={() => (milestoneToast = null)}
	/>
{/if}

<!-- Header -->
<div class="flex items-center justify-between mb-5">
	<div>
		<h1 class="text-3xl font-semibold tracking-tight">Tracker</h1>
		<p class="text-xs text-muted-foreground mt-0.5">
			{applications.length} application{applications.length !== 1 ? 's' : ''} tracked
		</p>
	</div>
	<div class="flex items-center gap-2">
		<a
			href="/api/applications/export?format=csv"
			download
			class="flex items-center gap-2 text-xs px-3 py-1.5 rounded-md border border-border hover:bg-accent transition-colors"
		>
			Export CSV
		</a>
		<button
			onclick={load}
			disabled={loading}
			class="flex items-center gap-2 text-xs px-3 py-1.5 rounded-md border border-border hover:bg-accent transition-colors disabled:opacity-50"
		>
			<RefreshCw size={13} class={loading ? 'animate-spin' : ''} />
			Refresh
		</button>
	</div>
</div>

<!-- Tabs -->
<div class="flex gap-1 mb-4 border-b border-border">
	<button
		onclick={() => (activeTab = 'sent')}
		aria-current={activeTab === 'sent' ? 'page' : undefined}
		class="px-3 py-1.5 text-xs font-medium rounded-t-md transition-colors {activeTab === 'sent'
			? 'bg-background border border-b-background border-border -mb-px text-foreground'
			: 'text-muted-foreground hover:text-foreground'}"
	>
		Sent
	</button>
	<button
		onclick={() => (activeTab = 'all')}
		class="px-3 py-1.5 text-xs font-medium rounded-t-md transition-colors {activeTab === 'all'
			? 'bg-background border border-b-background border-border -mb-px text-foreground'
			: 'text-muted-foreground hover:text-foreground'}"
	>
		All Applications
	</button>
	<button
		onclick={() => (activeTab = 'follow_up')}
		class="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-t-md transition-colors {activeTab === 'follow_up'
			? 'bg-background border border-b-background border-border -mb-px text-foreground'
			: 'text-muted-foreground hover:text-foreground'}"
	>
		Needs follow-up
		{#if followUpApplications.length > 0}
			<span
				class="inline-flex items-center justify-center min-w-[18px] h-[18px] px-1 rounded-full text-[11px] font-semibold bg-orange-500 text-background"
			>
				{followUpApplications.length}
			</span>
		{/if}
	</button>
</div>

{#if error}
	<div class="flex items-center gap-2 text-xs text-red-400 bg-red-500/10 border border-red-500/20 rounded-md px-3 py-2 mb-4">
		<AlertCircle size={13} />
		{error}
		<button onclick={() => (error = '')} class="ml-auto hover:text-red-300">✕</button>
	</div>
{/if}

{#if activeTab === 'sent'}
	{#if loading}
		<div class="h-40 max-w-5xl bg-muted rounded-lg animate-pulse"></div>
	{:else if !error || applications.length}
		<SentList {applications} onresolved={resolved} onboard={() => (activeTab = 'all')} />
	{/if}
{:else if activeTab === 'all'}
	{#if loading}
		<div class="flex gap-3 h-80">
			{#each Array(5) as _}
				<div class="w-60 flex-shrink-0 bg-muted rounded-lg animate-pulse"></div>
			{/each}
		</div>
	{:else if applications.length === 0}
		<div class="flex flex-col items-center justify-center py-20 gap-3 text-center">
			<FloatingEmoji emoji="📋" />
			<p class="text-muted-foreground text-sm font-medium">{appEmptyMessage}</p>
			<p class="text-muted-foreground text-xs">Prepare or apply to a job to see it here.</p>
			<a
				href="/queue"
				class="mt-2 text-xs px-4 py-2 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
			>
				Go to Jobs
			</a>
		</div>
	{:else}
		<div class="h-[calc(100dvh-290px)] min-h-96">
			<KanbanBoard
				{applications}
				on:update={handleUpdate}
				on:addEvent={handleAddEvent}
				on:resolved={handleResolved}
			/>
		</div>
	{/if}
{:else}
	<!-- Needs follow-up tab -->
	{#if loading}
		<div class="flex gap-3 h-80">
			{#each Array(3) as _}
				<div class="w-60 flex-shrink-0 bg-muted rounded-lg animate-pulse"></div>
			{/each}
		</div>
	{:else if followUpApplications.length === 0}
		<div class="flex flex-col items-center justify-center py-20 gap-3 text-center">
			<FloatingEmoji emoji="✅" />
			<p class="text-muted-foreground text-sm font-medium">All caught up!</p>
			<p class="text-muted-foreground text-xs">
				No applications are waiting for a follow-up right now.
			</p>
		</div>
	{:else}
		<div class="h-[calc(100dvh-290px)] min-h-96">
			<KanbanBoard
				applications={followUpApplications}
				on:update={handleUpdate}
				on:addEvent={handleAddEvent}
				on:resolved={handleResolved}
			/>
		</div>
	{/if}
{/if}
