<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { newSite } from '$lib/utils/newSite';
	import { Trash2 } from 'lucide-svelte';
	import { Button, Card, Chip, Field, Fold, Loading, Row, Rows } from '$lib/components/ui';

	interface Sources {
		llm: { configured: boolean };
	}

	interface CustomSiteItem {
		id: number;
		name: string;
		display_name: string | null;
		url: string | null;
		enabled: boolean;
		state: 'new' | 'visiting' | 'learnt' | 'asks' | 'not_learnt';
		way: 'feed' | 'pages' | null;
		learnt_at: string | null;
		only: string;
		asks_host: string;
		last_visit: string | null;
		last_found: number | null;
		problem: string;
	}

	let { error = $bindable('') }: { error: string } = $props();

	let sources = $state<Sources | null>(null);
	let sourcesLoading = $state(true);

	let customSitesList = $state<CustomSiteItem[]>([]);
	let customSitesLoading = $state(true);
	let newAddress = $state('');
	let newCompany = $state('');
	const toAdd = $derived(newSite(newAddress, newCompany));
	let addingCustomSite = $state(false);
	let visiting = $state<number[]>([]);

	interface ProbeResult {
		ok: boolean;
		latency_ms?: number;
		detail?: string;
		error?: string;
	}
	interface TestConnResult {
		generation: ProbeResult;
	}
	let testing = $state(false);
	let testResult = $state<TestConnResult | null>(null);
	let detectedModels = $state<string[]>([]);

	// Typed rows so the {#each} below doesn't widen to string | ProbeResult.
	let testRows = $derived(
		testResult
			? [
					{ label: 'Generation', r: testResult.generation }
				]
			: []
	);

	async function testConnection() {
		testing = true;
		testResult = null;
		detectedModels = [];
		try {
			testResult = await apiFetch<TestConnResult>('/api/settings/test-connection', {
				method: 'POST'
			});
			// Best-effort: list models the configured local endpoint advertises.
			try {
				const m = await apiFetch<{ base_url: string | null; models: string[] }>('/api/settings/models?role=llm');
				// Without a base_url the list is the form model's server, not this one.
				detectedModels = m.base_url ? m.models : [];
			} catch {
				//
			}
		} catch (e: any) {
			error = e.message ?? 'Connection test failed';
		} finally {
			testing = false;
		}
	}

	async function loadSources() {
		sourcesLoading = true;
		try {
			sources = await apiFetch<Sources>('/api/settings/sources');
		} catch {
			//
		} finally {
			sourcesLoading = false;
		}
	}

	async function loadCustomSites() {
		try {
			customSitesList = await apiFetch<CustomSiteItem[]>('/api/settings/custom-sites');
		} catch {
			//
		} finally {
			customSitesLoading = false;
		}
	}

	// The server sends UTC without a zone.
	function shortTime(at: string | null): string {
		if (!at) return 'never';
		return new Date(at.endsWith('Z') ? at : at + 'Z').toLocaleString([], {
			dateStyle: 'medium',
			timeStyle: 'short'
		});
	}

	const STATES: Record<CustomSiteItem['state'], { label: string; tone: 'plain' | 'good' | 'warn' | 'info' }> = {
		new: { label: 'Not visited', tone: 'plain' },
		visiting: { label: 'Visiting', tone: 'info' },
		learnt: { label: 'Known', tone: 'good' },
		asks: { label: 'Other address', tone: 'warn' },
		not_learnt: { label: 'Not learnt', tone: 'warn' }
	};

	async function addCustomSite() {
		if (!toAdd) return;
		addingCustomSite = true;
		try {
			const added = await apiFetch<CustomSiteItem>('/api/settings/custom-sites', {
				method: 'POST',
				body: JSON.stringify(toAdd)
			});
			newAddress = newCompany = '';
			await loadCustomSites();
			void visitCustomSite(added.id);
		} catch (e: any) {
			error = e.message ?? 'Add failed';
		} finally {
			addingCustomSite = false;
		}
	}

	// The first visit, or a new one: the answer comes after a minute or two.
	async function visitCustomSite(id: number, confirm = false) {
		visiting = [...visiting, id];
		try {
			const seen = await apiFetch<CustomSiteItem>(
				`/api/settings/custom-sites/${id}/visit?confirm=${confirm}`,
				{ method: 'POST' }
			);
			customSitesList = customSitesList.map((site) => (site.id === id ? seen : site));
		} catch (e: any) {
			error = e.message ?? 'The visit failed';
		} finally {
			visiting = visiting.filter((other) => other !== id);
		}
	}

	async function deleteCustomSite(id: number) {
		try {
			await apiFetch(`/api/settings/custom-sites/${id}`, { method: 'DELETE' });
			await loadCustomSites();
		} catch (e: any) {
			error = e.message ?? 'Delete failed';
		}
	}

	onMount(() => {
		loadSources();
		loadCustomSites();
		// A visit that started before this page was opened, or by Scan for Jobs.
		const look = setInterval(() => {
			if (customSitesList.some((site) => site.state === 'visiting')) loadCustomSites();
		}, 5000);
		return () => clearInterval(look);
	});
</script>

{#if sourcesLoading}
	<Card title="API Integrations"><Loading rows={2} /></Card>
{:else}
	<div class="page">
		<Card title="API Integrations">
			<div class="flex flex-wrap items-center justify-between gap-3">
				<div class="min-w-0">
					<h3 class="text-base font-semibold">LLM Provider</h3>
					<p class="max-w-[72ch] text-sm text-muted-foreground">
						Writes and adapts your CV. Uses your logged-in Claude Code or Codex CLI (no key), or LLM_API_KEY / LLM_BASE_URL if set.
					</p>
				</div>
				{#if sources?.llm?.configured}<Chip tone="good">Configured</Chip>{:else}<Chip tone="warn">Missing</Chip>{/if}
			</div>
			<div><Button onclick={testConnection} busy={testing}>{testing ? 'Testing…' : 'Test connection'}</Button></div>
			{#if testResult}
				<ul class="space-y-1.5 text-sm" role="status">
					{#each testRows as { label, r }}
						<li class="[overflow-wrap:anywhere]">
							<Chip tone={r.ok ? 'good' : 'bad'}>{r.ok ? 'OK' : 'Failed'}</Chip>
							<span class="font-medium">{label}</span>
							{#if r.ok}
								<span class="text-muted-foreground">{r.detail}{#if r.latency_ms != null} ({r.latency_ms} ms){/if}</span>
							{:else}
								<span class="text-red-400">{r.error}</span>
							{/if}
						</li>
					{/each}
				</ul>
				{#if detectedModels.length > 0}
					<Fold label="Models at endpoint" count={detectedModels.length}>{detectedModels.slice(0, 6).join(', ')}</Fold>
				{/if}
			{/if}
			<Fold label="Where the keys are">
				<p class="max-w-[72ch] text-muted-foreground">API keys are never stored in the database. Edit your <code>.env</code> file at the project root and restart the server to apply changes.</p>
			</Fold>
		</Card>

		<Card title="Custom Websites">
			<p class="max-w-[72ch] text-sm text-muted-foreground">Add the address of any company or careers page, also a plain home page. JobPilot visits it once, signed out, learns where its jobs are and how to read them, and comes back by itself.</p>

			{#if customSitesLoading}
				<Loading rows={2} />
			{:else}
				{#if customSitesList.length > 0}
					<Rows>
						{#each customSitesList as site (site.id)}
							{@const busy = visiting.includes(site.id) || site.state === 'visiting'}
							{@const look = STATES[busy ? 'visiting' : site.state]}
							<Row title={site.display_name ?? site.name}>
								{#snippet side()}<Chip tone={look.tone}>{look.label}</Chip>{/snippet}
								{#snippet actions()}
									{#if site.state === 'asks' && !busy}
										<Button onclick={() => visitCustomSite(site.id, true)} class="!whitespace-normal">Yes, read {site.asks_host}</Button>
									{/if}
									<Button {busy} onclick={() => visitCustomSite(site.id)}>{site.state === 'learnt' ? 'Learn again' : 'Learn'}</Button>
									<Button icon={Trash2} kind="danger" onclick={() => deleteCustomSite(site.id)} aria-label="Delete {site.display_name ?? site.name}" />
								{/snippet}
								<div class="space-y-1 text-sm text-muted-foreground">
									{#if busy}
										<p>Visiting the site. This takes a minute or two.</p>
									{:else if site.state === 'new'}
										<p>Not visited yet.</p>
									{:else if site.state === 'asks'}
										<p>Its jobs are on <span class="font-medium text-foreground">{site.asks_host}</span>. May JobPilot read them there?</p>
									{:else if site.state === 'learnt'}
										<p>
											Known since {shortTime(site.learnt_at)}, read {site.way === 'feed' ? 'from its feed' : 'from its pages'}.
											{#if site.last_found !== null}
												Last visit {shortTime(site.last_visit)}: {site.last_found} job{site.last_found === 1 ? '' : 's'} found.
											{/if}
										</p>
									{/if}
									{#if !busy && site.only}<p class="text-amber-400">This site is searched only with {site.only}: your other places are not searched there.</p>{/if}
									{#if !busy && site.problem}<p class="text-amber-400">{site.problem}</p>{/if}
									<p class="[overflow-wrap:anywhere]">{site.url ?? 'No URL'}</p>
								</div>
							</Row>
						{/each}
					</Rows>
				{:else}
					<p class="text-sm text-muted-foreground">No custom URLs configured yet.</p>
				{/if}

				<form onsubmit={(e) => { e.preventDefault(); addCustomSite(); }} class="flex flex-col gap-3">
					<p class="text-sm font-medium">Add New Source</p>
					<div class="grid grid-cols-1 items-center gap-3 md:grid-cols-[2fr_1fr_auto]">
						<Field label="Address of the site" bare>
							{#snippet children(a)}<input {...a} type="text" inputmode="url" placeholder="Address, for example company.com" bind:value={newAddress} required class="field" />{/snippet}
						</Field>
						<Field label="Company (optional)" bare>
							{#snippet children(a)}<input {...a} type="text" placeholder={toAdd && !newCompany ? toAdd.display_name : 'Company (optional)'} bind:value={newCompany} class="field" />{/snippet}
						</Field>
						<Button type="submit" disabled={addingCustomSite || !toAdd}>{addingCustomSite ? 'Adding...' : 'Add'}</Button>
					</div>
				</form>
			{/if}
		</Card>
	</div>
{/if}
