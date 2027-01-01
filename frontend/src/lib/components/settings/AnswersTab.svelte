<script lang="ts">
	import { dateTime } from '$lib/utils/dates';
	import { onMount } from 'svelte';
	import { Button, Card, Chip, Field, Fold, Loading, Notice, Row, Rows } from '$lib/components/ui';
	import { apiFetch } from '$lib/api';
	import type { AnswerClass, AnswerInput, AnswerRow, StarterEntry } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';

	const id = $props.id();
	const labels: Record<AnswerClass, string> = { fact: 'Stays the same', changes: 'Can change', company: 'One company', written: 'Written text' };
	const classes: AnswerClass[] = ['fact', 'changes', 'company', 'written'];
	const excerpt = (text: string) => (text.length > 60 ? `${text.slice(0, 60).trimEnd()}…` : text);
	const byJobPilot = (row: AnswerRow) => row.source === 'inferred' || row.source === 'default';
	let rows = $state<AnswerRow[]>([]);
	let starters = $state<StarterEntry[]>([]);
	let values = $state<Record<string, string>>({});
	let starterErrors = $state<Record<string, string>>({});
	let rowErrors = $state<Record<number, string>>({});
	let loading = $state(true);
	/** Open at the start when an answer is out of date; then only the owner opens and closes it. */
	let storedOpen = $state(false);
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

	async function load() {
		loading = true; loadError = '';
		try {
			[rows, starters] = await Promise.all([apiFetch<AnswerRow[]>('/api/answers'), apiFetch<StarterEntry[]>('/api/answers/starter')]);
			storedOpen ||= rows.some((row) => row.expired);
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
	<form onsubmit={(e) => { e.preventDefault(); save(); }} class="flex flex-col gap-4">
		<fieldset disabled={busy !== null} class="min-w-0">
			<legend class="sr-only">Answer details</legend>
			<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
				<div class="md:col-span-2">
					<Field label="Meaning" id={`${id}-meaning`}>{#snippet children(a)}<input {...a} type="text" required maxlength="1000" bind:value={meaning} class="field" />{/snippet}</Field>
				</div>
				<div class="md:col-span-2">
					<Field label="Answer" id={`${id}-value`}>{#snippet children(a)}<textarea {...a} required maxlength="20000" rows="4" bind:value class="field"></textarea>{/snippet}</Field>
				</div>
				<Field label="Class" id={`${id}-class`} hint={answerClass === 'changes' ? 'Asked again after 90 days.' : answerClass === 'company' ? 'Used only for that company.' : answerClass === 'written' ? 'Reusable written text; a company is optional.' : 'A fact that stays the same.'}>
					{#snippet children(a)}<select {...a} bind:value={answerClass} class="field">{#each classes as option}<option value={option}>{labels[option]}</option>{/each}</select>{/snippet}
				</Field>
				{#if answerClass === 'company' || answerClass === 'written'}
					<Field label={`Company${answerClass === 'written' ? ' (optional)' : ' (required)'}`} id={`${id}-company`}>{#snippet children(a)}<input {...a} type="text" required={answerClass === 'company'} maxlength="1000" bind:value={company} class="field" />{/snippet}</Field>
				{/if}
				<Field label="Language (optional)" id={`${id}-language`}>{#snippet children(a)}<input {...a} type="text" maxlength="100" bind:value={language} class="field" />{/snippet}</Field>
			</div>
		</fieldset>
		{#if formError}<Notice kind="bad">{formError}</Notice>{/if}
		<div class="flex flex-wrap gap-2.5">
			<Button type="submit" disabled={busy !== null}>{busy === 'form' ? 'Saving…' : 'Save answer'}</Button>
			{#if editing !== null}<Button kind="quiet" disabled={busy !== null} onclick={() => startEdit(null)}>Cancel</Button>{/if}
		</div>
	</form>
{/snippet}

<Card title="Answers">
	{#if loading}
		<Loading rows={4} />
	{:else if loadError}
		<Notice kind="bad">{loadError}</Notice>
		<div><Button onclick={load}>Retry</Button></div>
	{:else}
		<p class="max-w-[72ch] text-sm text-muted-foreground">Facts JobPilot may type into forms. Consent and sensitive questions (health, disability, origin, criminal record) are never stored.</p>
		{#if expiredCount}<Notice kind="warn">{expiredCount === 1 ? 'One stored answer is' : `${expiredCount} stored answers are`} out of date. JobPilot leaves such a question open until it is confirmed again.</Notice>{/if}
		{#if success}<Notice kind="good">{success}</Notice>{/if}

		<Fold label="Stored answers" count={rows.length} bind:open={storedOpen}>
		{#if !rows.length}<p class="text-sm text-muted-foreground">No answers stored yet.</p>{/if}
		<Rows>
			{#each sorted as row (row.id)}
				<Row title={row.meaning} sub={excerpt(row.value)}>
					{#snippet side()}{#if row.expired}<Chip tone="warn">Needs a new look</Chip>{:else}{labels[row.answer_class]}{/if}{/snippet}
					{#if editing === row.id}
						<h4 class="mb-3 text-base font-semibold">Edit answer</h4>
						{@render answerForm()}
					{:else}
						<p class="max-w-[72ch] whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{row.value}</p>
						<div class="mt-2 space-y-1 text-xs text-muted-foreground [overflow-wrap:anywhere]"><p>{labels[row.answer_class]}</p>{#if byJobPilot(row)}<p>{row.source === 'default' ? 'Chosen by JobPilot because it keeps the application open.' : 'Written by JobPilot from your CV, your answers or the posting, and checked by a second look.'} Press Still correct or Edit to make it yours.</p>{/if}{#if row.company}<p>Company: {row.company}</p>{/if}{#if row.language}<p>Language: {row.language}</p>{/if}<p>{byJobPilot(row) ? 'Saved' : 'Confirmed'} {dateTime(row.confirmed_at)}</p></div>
						<div class="mt-3 flex flex-wrap gap-2">
							{#if row.expired || byJobPilot(row)}<Button disabled={busy !== null} onclick={() => stillCorrect(row)}>Still correct</Button>{/if}
							<Button disabled={busy !== null} onclick={() => openEdit(row)}>Edit</Button>
							<Button kind="danger" disabled={busy !== null} onclick={() => remove(row)}>Delete</Button>
						</div>
					{/if}
					{#if rowErrors[row.id]}<div class="mt-2"><Notice kind="bad">{rowErrors[row.id]}</Notice></div>{/if}
				</Row>
			{/each}
		</Rows>
		</Fold>

		<Fold label="Common questions" count={common.length}>
			{#if !common.length}<p class="text-muted-foreground">No common questions left to add.</p>{/if}
			<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
				{#each common as entry, index (entry.meaning)}
					<form onsubmit={(e) => { e.preventDefault(); saveStarter(entry); }} class="flex min-w-0 flex-col justify-end gap-1.5">
						<label for={`${id}-starter-${index}`} class="text-sm font-medium">{entry.question}</label>
						<div class="flex items-center gap-2">
							{#if entry.options.length}
								<select id={`${id}-starter-${index}`} required disabled={busy !== null} bind:value={values[entry.meaning]} class="field"><option value="">Choose an answer</option>{#each entry.options as option}<option value={option}>{option}</option>{/each}</select>
							{:else}
								<input id={`${id}-starter-${index}`} type="text" required maxlength="20000" disabled={busy !== null} bind:value={values[entry.meaning]} class="field" />
							{/if}
							<Button type="submit" disabled={busy !== null} aria-label={`Save: ${entry.question}`}>{busy === `starter-${entry.meaning}` ? 'Saving…' : 'Save'}</Button>
						</div>
						{#if starterErrors[entry.meaning]}<Notice kind="bad">{starterErrors[entry.meaning]}</Notice>{/if}
					</form>
				{/each}
			</div>
		</Fold>

		{#if editing === null}<Fold label="Add answer">{@render answerForm()}</Fold>{/if}
	{/if}
</Card>
