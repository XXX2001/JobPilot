<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { AnswerClass, AnswerInput, AnswerRow, StarterEntry } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';

	const id = $props.id();
	const labels: Record<AnswerClass, string> = { fact: 'Stays the same', changes: 'Can change', company: 'One company', written: 'Written text' };
	const classes: AnswerClass[] = ['fact', 'changes', 'company', 'written'];
	const inputClass = 'w-full text-sm px-3.5 py-2.5 bg-background/50 border border-border/60 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/50 transition-all shadow-sm';
	const buttonClass = 'text-sm font-medium px-4 py-2 rounded-lg border border-border/60 hover:bg-accent disabled:opacity-50';
	const byJobPilot = (row: AnswerRow) => row.source === 'inferred' || row.source === 'default';
	let rows = $state<AnswerRow[]>([]);
	let starters = $state<StarterEntry[]>([]);
	let values = $state<Record<string, string>>({});
	let starterErrors = $state<Record<string, string>>({});
	let rowErrors = $state<Record<number, string>>({});
	let loading = $state(true);
	let loadError = $state('');
	let busy = $state<string | null>(null);
	let success = $state('');
	let editing = $state<number | null>(null);
	let meaning = $state('');
	let value = $state('');
	let answerClass = $state<AnswerClass>('fact');
	let company = $state('');
	let language = $state('');
	let formError = $state('');
	const normal = (text: string) => text.toLowerCase().replace(/\s+/g, '');
	const common = $derived(starters.filter((entry) => !entry.answered && !rows.some((row) => !row.company && !row.language && normal(row.meaning) === normal(entry.meaning))));
	const expiredCount = $derived(rows.filter((row) => row.expired).length);
	const sorted = $derived([...rows].sort((a, b) => Number(b.expired) - Number(a.expired) || a.id - b.id));

	function date(text: string) {
		return new Date(/(?:Z|[+-]\d{2}:\d{2})$/i.test(text) ? text : `${text}Z`).toLocaleString();
	}
	async function load() {
		loading = true; loadError = '';
		try {
			[rows, starters] = await Promise.all([apiFetch<AnswerRow[]>('/api/answers'), apiFetch<StarterEntry[]>('/api/answers/starter')]);
		} catch (e) { loadError = errorText(e); }
		finally { loading = false; }
	}
	function refreshAnswered() {
		starters = starters.map((entry) => ({ ...entry, answered: rows.some((row) => !row.expired && !row.company && !row.language && normal(row.meaning) === normal(entry.meaning)) }));
	}
	function replace(row: AnswerRow) {
		rows = rows.some((item) => item.id === row.id) ? rows.map((item) => item.id === row.id ? row : item) : [...rows, row];
		refreshAnswered();
	}
	function startEdit(row: AnswerRow | null) {
		editing = row?.id ?? null;
		meaning = row?.meaning ?? ''; value = row?.value ?? '';
		answerClass = row?.answer_class ?? 'fact'; company = row?.company ?? ''; language = row?.language ?? '';
		formError = ''; success = '';
		savedDraft = draft;
	}
	const draft = $derived(JSON.stringify([meaning, value, answerClass, company, language]));
	let savedDraft = $state(JSON.stringify(['', '', 'fact', '', '']));
	function openEdit(row: AnswerRow) {
		if (draft !== savedDraft && !confirm('Discard the answer you are writing?')) return;
		startEdit(row);
	}
	async function save() {
		if (busy) return;
		formError = ''; success = '';
		const body: Required<AnswerInput> = {
			meaning: meaning.trim(), value: value.trim(), answer_class: answerClass,
			language: language.trim() || null,
			company: answerClass === 'company' || answerClass === 'written' ? company.trim() || null : null
		};
		if (!body.meaning || !body.value || (answerClass === 'company' && !body.company)) { formError = 'Fill in the meaning, answer and any required company.'; return; }
		busy = 'form';
		try {
			replace(await apiFetch<AnswerRow>(editing === null ? '/api/answers' : `/api/answers/${editing}`, { method: editing === null ? 'POST' : 'PUT', body: JSON.stringify(body) }));
			startEdit(null); success = 'Answer saved.';
		} catch (e) { formError = errorText(e); }
		finally { busy = null; }
	}
	async function saveStarter(entry: StarterEntry) {
		if (busy) return;
		const value = values[entry.meaning]?.trim();
		starterErrors[entry.meaning] = ''; success = '';
		if (!value) { starterErrors[entry.meaning] = 'Enter an answer.'; return; }
		busy = `starter-${entry.meaning}`;
		try {
			replace(await apiFetch<AnswerRow>('/api/answers', { method: 'POST', body: JSON.stringify({ meaning: entry.meaning, value, answer_class: entry.answer_class }) }));
			values[entry.meaning] = ''; success = 'Answer saved.';
		} catch (e) { starterErrors[entry.meaning] = errorText(e); }
		finally { busy = null; }
	}
	async function stillCorrect(row: AnswerRow) {
		if (busy) return;
		busy = `row-${row.id}`; rowErrors[row.id] = ''; success = '';
		const { meaning, value, answer_class, language, company } = row;
		try {
			replace(await apiFetch<AnswerRow>(`/api/answers/${row.id}`, { method: 'PUT', body: JSON.stringify({ meaning, value, answer_class, language, company }) }));
			success = 'Answer confirmed.';
		} catch (e) { rowErrors[row.id] = errorText(e); }
		finally { busy = null; }
	}
	async function remove(row: AnswerRow) {
		if (busy || !confirm('Delete this stored answer?')) return;
		busy = `row-${row.id}`; rowErrors[row.id] = ''; success = '';
		try {
			await apiFetch<void>(`/api/answers/${row.id}`, { method: 'DELETE' });
			rows = rows.filter((item) => item.id !== row.id); refreshAnswered();
			if (editing === row.id) startEdit(null);
			success = 'Answer deleted.';
		} catch (e) { rowErrors[row.id] = errorText(e); }
		finally { busy = null; }
	}
	onMount(load);
</script>

{#snippet answerForm()}
	<form onsubmit={(e) => { e.preventDefault(); save(); }} class="space-y-4">
		<h3 class="font-semibold">{editing === null ? 'Add answer' : 'Edit answer'}</h3>
		<fieldset disabled={busy !== null} class="space-y-4">
			<legend class="sr-only">Answer details</legend>
			<div class="space-y-1.5"><label for={`${id}-meaning`} class="text-sm font-medium">Meaning</label><input id={`${id}-meaning`} type="text" required maxlength="1000" bind:value={meaning} class={inputClass} /></div>
			<div class="space-y-1.5"><label for={`${id}-value`} class="text-sm font-medium">Answer</label><textarea id={`${id}-value`} required maxlength="20000" rows="4" bind:value class={inputClass}></textarea></div>
			<div class="space-y-1.5">
				<label for={`${id}-class`} class="text-sm font-medium">Class</label>
				<select id={`${id}-class`} bind:value={answerClass} aria-describedby={`${id}-class-help`} class={inputClass}>{#each classes as option}<option value={option}>{labels[option]}</option>{/each}</select>
				<p id={`${id}-class-help`} class="text-xs text-muted-foreground">{answerClass === 'changes' ? 'Asked again after 90 days.' : answerClass === 'company' ? 'Used only for that company.' : answerClass === 'written' ? 'Reusable written text; a company is optional.' : 'A fact that stays the same.'}</p>
			</div>
			{#if answerClass === 'company' || answerClass === 'written'}<div class="space-y-1.5"><label for={`${id}-company`} class="text-sm font-medium">Company{answerClass === 'written' ? ' (optional)' : ' (required)'}</label><input id={`${id}-company`} type="text" required={answerClass === 'company'} maxlength="1000" bind:value={company} class={inputClass} /></div>{/if}
			<div class="space-y-1.5"><label for={`${id}-language`} class="text-sm font-medium">Language (optional)</label><input id={`${id}-language`} type="text" maxlength="100" bind:value={language} class={inputClass} /></div>
		</fieldset>
		{#if formError}<p role="alert" class="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm">{formError}</p>{/if}
		<div class="flex flex-wrap gap-2">
			<button type="submit" disabled={busy !== null} class="text-sm font-medium px-5 py-2.5 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 shadow-sm disabled:opacity-50">{busy === 'form' ? 'Saving…' : 'Save answer'}</button>
			{#if editing !== null}<button type="button" disabled={busy !== null} onclick={() => startEdit(null)} class={buttonClass}>Cancel</button>{/if}
		</div>
	</form>
{/snippet}

{#if loading}
	<div class="space-y-3 animate-pulse">{#each Array(4) as _}<div class="h-20 bg-card border border-border/30 rounded-xl"></div>{/each}</div>
{:else if loadError}
	<div role="alert" class="rounded-xl border border-destructive/30 bg-destructive/10 p-4 text-sm"><p>{loadError}</p><button type="button" onclick={load} class={`mt-3 ${buttonClass}`}>Retry</button></div>
{:else}
	<div class="space-y-6">
		<div class="space-y-2">
			<h2 class="text-xl font-semibold">Answers</h2>
			<p class="text-sm text-muted-foreground">Facts JobPilot may type into forms. Consent and sensitive questions (health, disability, origin, criminal record) are never stored; you answer those in the form.</p>
		</div>
		{#if expiredCount}<p class="text-sm rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">{expiredCount === 1 ? 'One stored answer needs' : `${expiredCount} stored answers need`} a new look. Until you confirm again, JobPilot leaves such a question open.</p>{/if}
		{#if success}<p role="status" class="text-sm">{success}</p>{/if}
		<section class="bg-card border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm space-y-5">
			<h3 class="font-semibold">Common questions</h3>
			{#if !common.length}<p class="text-sm text-muted-foreground">No common questions left to add.</p>{/if}
			{#each common as entry, index (entry.meaning)}
				<form onsubmit={(e) => { e.preventDefault(); saveStarter(entry); }} class="space-y-2">
					<label for={`${id}-starter-${index}`} class="text-sm font-medium">{entry.question}</label>
					<div class="flex items-center gap-2">
					{#if entry.options.length}
						<select id={`${id}-starter-${index}`} required disabled={busy !== null} bind:value={values[entry.meaning]} class={inputClass}><option value="">Choose an answer</option>{#each entry.options as option}<option value={option}>{option}</option>{/each}</select>
					{:else}
						<input id={`${id}-starter-${index}`} type="text" required maxlength="20000" disabled={busy !== null} bind:value={values[entry.meaning]} class={inputClass} />
					{/if}
					<button type="submit" disabled={busy !== null} aria-label={`Save: ${entry.question}`} class={`shrink-0 ${buttonClass}`}>{busy === `starter-${entry.meaning}` ? 'Saving…' : 'Save'}</button>
					</div>
					{#if starterErrors[entry.meaning]}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{starterErrors[entry.meaning]}</p>{/if}
				</form>
			{/each}
		</section>
		<section class="space-y-4">
			<h3 class="font-semibold">Stored answers</h3>
			{#if !rows.length}<p class="text-sm text-muted-foreground">No answers stored yet.</p>{/if}
			{#each sorted as row (row.id)}
				<article class="bg-card border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm space-y-3 min-w-0">
					{#if editing === row.id}
						{@render answerForm()}
					{:else}
						<h4 class="font-medium break-words">{row.meaning}</h4>
						<p class="whitespace-pre-wrap break-words text-sm">{row.value}</p>
						<div class="text-xs text-muted-foreground space-y-1 break-words"><p>{labels[row.answer_class]}</p>{#if byJobPilot(row)}<p>{row.source === 'default' ? 'Chosen by JobPilot because it keeps the application open.' : 'Written by JobPilot from your CV, your answers or the posting, and checked by a second look.'} Press Still correct or Edit to make it yours.</p>{/if}{#if row.company}<p>Company: {row.company}</p>{/if}{#if row.language}<p>Language: {row.language}</p>{/if}<p>{byJobPilot(row) ? 'Saved' : 'Confirmed'} {date(row.confirmed_at)}</p></div>
						{#if row.expired}<p class="text-sm font-medium rounded-lg border border-amber-500/40 bg-amber-500/10 p-2">Needs a new look</p>{/if}
						<div class="flex flex-wrap gap-2">
							{#if row.expired || byJobPilot(row)}<button type="button" disabled={busy !== null} onclick={() => stillCorrect(row)} class={buttonClass}>Still correct</button>{/if}
							<button type="button" disabled={busy !== null} onclick={() => openEdit(row)} class={buttonClass}>Edit</button>
							<button type="button" disabled={busy !== null} onclick={() => remove(row)} class={buttonClass}>Delete</button>
						</div>
					{/if}
					{#if rowErrors[row.id]}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{rowErrors[row.id]}</p>{/if}
				</article>
			{/each}
		</section>
		{#if editing === null}<section class="bg-card border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm">{@render answerForm()}</section>{/if}
	</div>
{/if}
