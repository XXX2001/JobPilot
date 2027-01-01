<script lang="ts">
	import { onMount } from 'svelte';
	import { Button, Card, Field, Fold, Loading, Notice } from '$lib/components/ui';
	import ChipInput from './ChipInput.svelte';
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

{#if loading}
	<Card title="Criteria"><Loading rows={5} /></Card>
{:else if loadError}
	<Card title="Criteria">
		<Notice kind="bad">{loadError}</Notice>
		<div><Button onclick={load}>Retry</Button></div>
	</Card>
{:else}
	<form onsubmit={(e) => { e.preventDefault(); save(); }}>
		<Card title="Criteria" sub={confirmed ? `Confirmed ${date(confirmed)}` : 'Not given yet'}>
			<p class="max-w-[72ch] text-sm text-muted-foreground">JobPilot sorts new jobs into apply, maybe and skip with these. A criterion left empty is never a reason to skip a job. Changing criteria sorts the waiting jobs again.</p>
			<fieldset disabled={saving} class="min-w-0">
				<legend class="sr-only">Job criteria</legend>
				<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
					{#each groups as group}
						<ChipInput
							id={`${id}-${group.key}`}
							label={group.label}
							hint="Press Enter to add. Up to 30 items, 80 characters each."
							error={chipErrors[group.key]}
							chips={chips[group.key]}
							bind:draft={drafts[group.key]}
							suggestions={group.suggestions}
							oninput={() => { chipErrors[group.key] = ''; success = ''; }}
							onadd={() => add(group.key)}
							onpick={(suggestion) => { add(group.key, suggestion); success = ''; }}
							onremove={(chip) => { chips[group.key] = chips[group.key].filter((item) => item !== chip); chipErrors[group.key] = ''; success = ''; }}
						/>
					{/each}
					<div class="flex min-w-0 flex-col gap-5">
						<fieldset>
							<legend class="text-sm font-medium">Technician jobs</legend>
							<div class="flex flex-wrap gap-x-5">
								{#each [{ value: null, label: 'Not decided' }, { value: true, label: 'Yes' }, { value: false, label: 'No' }] as option}
									<label class="flex min-h-11 items-center gap-2 text-sm"><input type="radio" name={`${id}-technician`} value={option.value} bind:group={technician} onchange={() => success = ''} class="check" />{option.label}</label>
								{/each}
							</div>
						</fieldset>
						<Field label="Lowest yearly gross salary in euros" id={`${id}-salary`}>
							{#snippet children(a)}
								<input {...a} type="number" min="0" step="1" bind:value={salary} oninput={() => success = ''} class="field" />
							{/snippet}
						</Field>
					</div>
				</div>
			</fieldset>
			<Fold label="What is sent">
				<p class="max-w-[72ch] text-muted-foreground">To sort a job, JobPilot sends the posting, these criteria and the text of your CV to a model. Contact details are removed from that text as far as they can be recognised. The model is the one you confirmed under Form model, or your writing model while that is off.</p>
			</Fold>
			{#if error}<Notice kind="bad">{error}</Notice>{/if}
			{#if success}<Notice kind="good">{success}</Notice>{/if}
			<div><Button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save criteria'}</Button></div>
		</Card>
	</form>
{/if}
