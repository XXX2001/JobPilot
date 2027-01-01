<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { AlertCircle, CheckCircle2, Info, Globe, Trash2, Cpu, Plus, Loader2, Zap, XCircle } from 'lucide-svelte';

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
	let newCustomSite = $state({ name: '', url: '', display_name: '' });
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

	async function addCustomSite() {
		if (!newCustomSite.name.trim() || !newCustomSite.url.trim()) return;
		addingCustomSite = true;
		try {
			const added = await apiFetch<CustomSiteItem>('/api/settings/custom-sites', {
				method: 'POST',
				body: JSON.stringify(newCustomSite)
			});
			newCustomSite = { name: '', url: '', display_name: '' };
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
	<div class="space-y-4 animate-pulse">
		{#each Array(2) as _}<div class="h-24 bg-card border border-border/30 rounded-xl"></div>{/each}
	</div>
{:else}
	<div class="space-y-8">
		<!-- API Configs -->
		<section>
			<div class="mb-4">
				<h2 class="text-xl font-semibold mb-1">API Integrations</h2>
				<p class="text-sm text-muted-foreground">Manage your third-party API configurations via the <code class="text-xs bg-muted px-1 py-0.5 rounded text-foreground">.env</code> file.</p>
			</div>
			
			<div class="grid grid-cols-1 gap-4">
				<!-- LLM provider -->
				<div class="p-5 bg-card border border-border/50 rounded-xl shadow-sm relative overflow-hidden group hover:border-border transition-colors">
					<div class="absolute top-0 right-0 w-32 h-32 bg-accent/5 rounded-full blur-2xl -mr-10 -mt-10 group-hover:bg-accent/10 transition-colors"></div>
					<div class="relative flex flex-col h-full">
						<div class="flex items-start justify-between mb-4">
							<div class="flex items-center gap-3">
								<div class="w-10 h-10 rounded-lg bg-background border border-border/60 flex items-center justify-center shadow-sm">
									<Cpu size={18} class="text-accent-foreground" />
								</div>
								<div>
									<h3 class="text-base font-semibold">LLM Provider</h3>
									<p class="text-xs text-muted-foreground">LLM Engine</p>
								</div>
							</div>
							{#if sources?.llm?.configured}
								<span class="flex items-center gap-1 text-[11px] uppercase tracking-wider font-bold text-green-400 bg-green-500/10 border border-green-500/20 px-2 py-1 rounded-md">
									<CheckCircle2 size={12} /> Configured
								</span>
							{:else}
								<span class="flex items-center gap-1 text-[11px] uppercase tracking-wider font-bold text-yellow-500 bg-yellow-500/10 border border-yellow-500/20 px-2 py-1 rounded-md">
									<AlertCircle size={12} /> Missing
								</span>
							{/if}
						</div>
						
						<div class="mt-auto pt-2">
							<p class="text-xs text-muted-foreground leading-relaxed mt-2">
								Uses your logged-in Claude Code or Codex CLI (no key), or <code class="text-[11px] bg-muted px-1 py-0.5 rounded text-foreground">LLM_API_KEY</code> / <code class="text-[11px] bg-muted px-1 py-0.5 rounded text-foreground">LLM_BASE_URL</code> if set. Used for CV tailoring.
							</p>

							<button type="button" onclick={testConnection} disabled={testing}
								class="mt-3 inline-flex items-center gap-2 text-xs font-medium px-3 py-2 rounded-lg bg-secondary text-secondary-foreground hover:bg-secondary/80 border border-border transition-all shadow-sm disabled:opacity-50">
								{#if testing}<Loader2 size={14} class="animate-spin" />{:else}<Zap size={14} />{/if}
								{testing ? 'Testing…' : 'Test connection'}
							</button>

							{#if testResult}
								<div class="mt-3 space-y-1.5 text-xs">
									{#each testRows as { label, r }}
										<div class="flex items-start gap-2 p-2 bg-background/50 rounded border border-border/40">
											{#if r.ok}
												<CheckCircle2 size={14} class="text-green-400 mt-0.5 flex-shrink-0" />
											{:else}
												<XCircle size={14} class="text-red-400 mt-0.5 flex-shrink-0" />
											{/if}
											<div class="min-w-0">
												<span class="font-medium text-foreground">{label}</span>
												{#if r.ok}
													<span class="text-muted-foreground"> — {r.detail}{#if r.latency_ms != null} ({r.latency_ms} ms){/if}</span>
												{:else}
													<span class="text-red-400 break-words"> — {r.error}</span>
												{/if}
											</div>
										</div>
									{/each}
									{#if detectedModels.length > 0}
										<p class="text-muted-foreground pt-1">
											Models at endpoint: <code class="text-[11px] bg-muted px-1 py-0.5 rounded text-foreground">{detectedModels.slice(0, 6).join(', ')}</code>
										</p>
									{/if}
								</div>
							{/if}
						</div>
					</div>
				</div>
			</div>

			<div class="flex items-start gap-3 p-4 mt-4 bg-muted/30 border border-border/40 rounded-xl text-sm text-muted-foreground">
				<Info size={16} class="mt-0.5 flex-shrink-0 text-primary" />
				<p>API keys are never stored in the database. Edit your <code class="bg-background border border-border/50 px-1.5 py-0.5 rounded text-foreground text-xs shadow-sm">.env</code> file at the project root and restart the server to apply changes.</p>
			</div>
		</section>

		<!-- Custom Sites -->
		<section>
			<div class="mb-4 flex items-center justify-between">
				<div>
					<h3 class="text-xl font-semibold mb-1">Custom Websites</h3>
					<p class="text-sm text-muted-foreground">Add the address of any company or careers page, also a plain home page. JobPilot visits it once, signed out, learns where its jobs are and how to read them, and comes back by itself.</p>
				</div>
			</div>

			{#if customSitesLoading}
				<div class="h-16 bg-card rounded-xl animate-pulse border border-border/30"></div>
			{:else}
				<div class="bg-card border border-border/50 rounded-xl overflow-hidden shadow-sm">
					{#if customSitesList.length > 0}
						<div class="divide-y divide-border/40">
							{#each customSitesList as site (site.id)}
								{@const busy = visiting.includes(site.id) || site.state === 'visiting'}
								<div class="flex items-center gap-4 p-4 hover:bg-muted/20 transition-colors">
									<div class="w-8 h-8 rounded-full bg-background flex items-center justify-center border border-border/60 flex-shrink-0">
										<Globe size={14} class="text-muted-foreground" />
									</div>
									<div class="flex-1 min-w-0 grid grid-cols-1 md:grid-cols-2 gap-2">
										<p class="text-sm font-medium text-foreground truncate">{site.display_name ?? site.name}</p>
										<p class="text-xs text-muted-foreground truncate font-mono bg-background/50 w-fit px-2 py-0.5 rounded border border-border/30">{site.url ?? 'No URL'}</p>
										<div class="md:col-span-2 text-xs text-muted-foreground space-y-0.5">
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
											{#if !busy && site.only}<p class="text-yellow-500">This site is searched only with <span class="font-mono">{site.only}</span>: your other places are not searched there.</p>{/if}
											{#if !busy && site.problem}<p class="text-yellow-500">{site.problem}</p>{/if}
										</div>
									</div>
									{#if site.state === 'asks' && !busy}
										<button type="button" onclick={() => visitCustomSite(site.id, true)}
											class="text-xs font-medium px-3 py-2 rounded-lg bg-secondary text-secondary-foreground hover:bg-secondary/80 border border-border whitespace-nowrap">
											Yes, read {site.asks_host}
										</button>
									{/if}
									<button type="button" disabled={busy} onclick={() => visitCustomSite(site.id)}
										class="inline-flex items-center gap-1.5 text-xs font-medium px-3 py-2 rounded-lg bg-secondary text-secondary-foreground hover:bg-secondary/80 border border-border disabled:opacity-50 whitespace-nowrap">
										{#if busy}<Loader2 size={14} class="animate-spin" />{/if}
										{site.state === 'learnt' ? 'Learn again' : 'Learn'}
									</button>
									<button type="button" onclick={() => deleteCustomSite(site.id)}
										class="text-muted-foreground hover:text-red-400 hover:bg-red-400/10 p-2 rounded-lg transition-colors"
										aria-label="Delete {site.display_name ?? site.name}">
										<Trash2 size={16} />
									</button>
								</div>
							{/each}
						</div>
					{:else}
						<div class="p-8 text-center border-b border-border/40">
							<p class="text-sm text-muted-foreground">No custom URLs configured yet.</p>
						</div>
					{/if}
					
					<form onsubmit={(e) => { e.preventDefault(); addCustomSite(); }} class="p-4 bg-muted/10">
						<p class="text-xs font-medium text-foreground mb-3 uppercase tracking-wider">Add New Source</p>
						<div class="flex flex-col md:flex-row gap-3">
							<input type="text" placeholder="Short id (e.g. company_careers)" bind:value={newCustomSite.name} required
								class="flex-1 min-w-[140px] text-sm px-3.5 py-2.5 bg-background border border-border/60 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/50 transition-all shadow-sm" />
							<input type="text" placeholder="Display name" bind:value={newCustomSite.display_name}
								class="flex-1 min-w-[140px] text-sm px-3.5 py-2.5 bg-background border border-border/60 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/50 transition-all shadow-sm" />
							<input type="url" placeholder="https://url..." bind:value={newCustomSite.url} required
								class="flex-[2] min-w-[200px] text-sm px-3.5 py-2.5 bg-background border border-border/60 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/50 transition-all shadow-sm" />
							<button type="submit" disabled={addingCustomSite || !newCustomSite.name.trim() || !newCustomSite.url.trim()}
								class="flex items-center justify-center gap-2 text-sm font-medium px-5 py-2.5 rounded-lg bg-secondary text-secondary-foreground hover:bg-secondary/80 border border-border transition-all shadow-sm disabled:opacity-50 whitespace-nowrap">
								<Plus size={16} />
								{addingCustomSite ? 'Adding...' : 'Add'}
							</button>
						</div>
					</form>
				</div>
			{/if}
		</section>
	</div>
{/if}
