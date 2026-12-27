<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { Criteria, CriteriaResponse } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';

	let { dirty = $bindable(false) }: { dirty?: boolean } = $props();
	const id = $props.id();
	type ChipKey = 'contracts' | 'levels' | 'regions';
	const groups: { key: ChipKey; label: string; suggestions: string[] }[] = [
		{ key: 'contracts', label: 'Contract types', suggestions: ['Permanent (CDI)', 'Fixed-term (CDD)', 'Freelance', 'Internship', 'Apprenticeship', 'PhD contract'] },
		{ key: 'levels', label: 'Level', suggestions: ['Entry level', 'Junior', 'Mid-level', 'Senior'] },
		{ key: 'regions', label: 'Regions', suggestions: [] }
	];
	let chips = $state<Record<ChipKey, string[]>>({ contracts: [], levels: [], regions: [] });
	let drafts = $state<Record<ChipKey, string>>({ contracts: '', levels: '', regions: '' });
	let chipErrors = $state<Record<ChipKey, string>>({ contracts: '', levels: '', regions: '' });
	let technician = $state<boolean | null>(null);
	// An emptied number input is null, never 0.
	let salary = $state<number | null>(null);
	let confirmed = $state<string | null>(null);
	let baseline = $state('');
	let loaded = $state(false);
	let loading = $state(true);
	let saving = $state(false);
	let loadError = $state('');
	let error = $state('');
	let success = $state('');
	const fields = $derived(JSON.stringify({ chips, drafts, technician, salary }));
	$effect(() => { dirty = loaded && fields !== baseline; });

	function date(value: string) {
		return new Date(/(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`).toLocaleString();
	}
	function accept(response: CriteriaResponse) {
		const value = response.criteria;
		chips = { contracts: value?.contracts ?? [], levels: value?.levels ?? [], regions: value?.regions ?? [] };
		drafts = { contracts: '', levels: '', regions: '' };
		chipErrors = { contracts: '', levels: '', regions: '' };
		technician = value?.technician_ok ?? null;
		salary = value?.salary_floor ?? null;
		confirmed = value?.confirmed_at ?? null;
		baseline = JSON.stringify({ chips, drafts, technician, salary });
		loaded = true;
	}
	async function load() {
		loading = true; loadError = '';
		try { accept(await apiFetch<CriteriaResponse>('/api/shortlist/criteria')); }
		catch (e) { loadError = errorText(e); }
		finally { loading = false; }
	}
	function add(key: ChipKey, text = drafts[key]): boolean {
		const value = text.trim();
		chipErrors[key] = '';
		if (value.length > 80) { chipErrors[key] = 'Use 80 characters or fewer.'; return false; }
		const duplicate = chips[key].some((chip) => chip.toLowerCase() === value.toLowerCase());
		if (value && !duplicate) {
			if (chips[key].length >= 30) { chipErrors[key] = 'Use 30 items or fewer.'; return false; }
			chips[key] = [...chips[key], value];
		}
		if (text === drafts[key]) drafts[key] = '';
		return true;
	}
	async function save() {
		if (saving) return;
		error = ''; success = '';
		const valid = groups.map(({ key }) => add(key)).every(Boolean);
		if (!valid) return;
		if (salary !== null && (!Number.isSafeInteger(salary) || salary < 0)) { error = 'Enter a whole salary of zero or more, or leave it empty.'; return; }
		const body: Criteria = { ...chips, technician_ok: technician, salary_floor: salary };
		saving = true;
		try {
			accept(await apiFetch<CriteriaResponse>('/api/shortlist/criteria', { method: 'PUT', body: JSON.stringify(body) }));
			success = 'Criteria saved.';
		} catch (e) { error = errorText(e); }
		finally { saving = false; }
	}
	onMount(load);
</script>

<style>
	@import url('https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700&display=swap');
	.font-heading {
		font-family: 'Outfit', sans-serif;
	}
</style>

{#if loading}
	<div class="space-y-4 animate-pulse"><div class="h-96 bg-card/50 border border-border/30 rounded-2xl"></div></div>
{:else if loadError}
	<div role="alert" class="rounded-xl border border-destructive/30 bg-destructive/10 p-4 text-sm">
		<p>{loadError}</p><button type="button" onclick={load} class="mt-3 rounded-lg border border-border px-4 py-2 hover:bg-accent">Retry</button>
	</div>
{:else}
	<form onsubmit={(e) => { e.preventDefault(); save(); }} class="space-y-6">
		<div class="bg-card/40 border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm space-y-6">
			<div class="space-y-2">
				<h2 class="text-xl font-semibold font-heading">Criteria</h2>
				<p class="text-sm text-muted-foreground">JobPilot sorts new jobs into apply, maybe and skip with these. A criterion left empty is never a reason to skip a job.</p>
				<p class="text-xs text-muted-foreground">{confirmed ? `Confirmed ${date(confirmed)}` : 'Not given yet'}</p>
			</div>
			<div class="space-y-2">
				<h3 class="font-heading font-semibold text-sm">What is sent</h3>
				<p class="text-sm text-muted-foreground">To sort a job, JobPilot sends the posting, these criteria and the text of your CV to a model. Contact details are removed from that text as far as they can be recognised. The model is the one you confirmed under Form model, or your writing model while that is off.</p>
			</div>
			<fieldset disabled={saving} class="space-y-6">
				<legend class="sr-only">Job criteria</legend>
				{#each groups as group}
					<div class="space-y-2">
						<label for={`${id}-${group.key}`} class="text-sm font-medium text-foreground/90">{group.label}</label>
						<div class="flex flex-wrap gap-2 p-2.5 bg-background/50 border border-border/60 rounded-lg min-h-[46px] focus-within:ring-2 focus-within:ring-primary/20 focus-within:border-primary/50 shadow-sm">
							{#each chips[group.key] as chip}
								<span class="inline-flex max-w-full items-center gap-1.5 text-xs font-medium bg-primary/15 text-primary border border-primary/20 px-2.5 py-1 rounded-md">
									<span class="min-w-0 break-words">{chip}</span>
									<button type="button" aria-label={`Remove ${chip}`} onclick={() => { chips[group.key] = chips[group.key].filter((item) => item !== chip); chipErrors[group.key] = ''; success = ''; }} class="shrink-0 rounded px-1 hover:bg-primary/20">×</button>
								</span>
							{/each}
							<input id={`${id}-${group.key}`} type="text" bind:value={drafts[group.key]} oninput={() => { chipErrors[group.key] = ''; success = ''; }} onkeydown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(group.key); } }} aria-describedby={`${id}-${group.key}-help`} class="min-w-[120px] flex-1 bg-transparent p-1 text-sm focus:outline-none" />
						</div>
						<p id={`${id}-${group.key}-help`} class="text-xs text-muted-foreground">Press Enter to add. Up to 30 items, 80 characters each.</p>
						{#if chipErrors[group.key]}<p role="alert" class="text-sm text-destructive">{chipErrors[group.key]}</p>{/if}
						<div class="flex flex-wrap gap-2">
							{#each group.suggestions as suggestion}
								<button type="button" onclick={() => { add(group.key, suggestion); success = ''; }} class="text-xs px-2.5 py-1.5 rounded-md border border-border/60 hover:bg-accent">{suggestion}</button>
							{/each}
						</div>
					</div>
				{/each}
				<fieldset class="space-y-2">
					<legend class="mb-2 text-sm font-medium">Technician jobs</legend>
					{#each [{ value: null, label: 'Not decided' }, { value: true, label: 'Yes' }, { value: false, label: 'No' }] as option}
						<label class="flex items-center gap-2 text-sm"><input type="radio" name={`${id}-technician`} value={option.value} bind:group={technician} onchange={() => success = ''} class="accent-primary" />{option.label}</label>
					{/each}
				</fieldset>
				<div class="space-y-1.5">
					<label for={`${id}-salary`} class="text-sm font-medium">Lowest yearly gross salary in euros</label>
					<input id={`${id}-salary`} type="number" min="0" step="1" bind:value={salary} oninput={() => success = ''} class="w-full text-sm px-3.5 py-2.5 bg-background/50 border border-border/60 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/50 shadow-sm" />
				</div>
			</fieldset>
		</div>
		<p class="text-sm text-muted-foreground">Changing criteria sorts the waiting jobs again.</p>
		{#if error}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{error}</p>{/if}
		{#if success}<p role="status" class="text-sm">{success}</p>{/if}
		<div class="flex justify-end"><button type="submit" disabled={saving} class="text-sm font-medium px-5 py-2.5 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 shadow-sm disabled:opacity-50">{saving ? 'Saving…' : 'Save criteria'}</button></div>
	</form>
{/if}
