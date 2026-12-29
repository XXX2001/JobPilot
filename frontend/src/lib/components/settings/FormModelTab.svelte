<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { FormMode, FormModelStatus, FormModelTestResult } from '$lib/types/assist';
	import ModelUse from './ModelUse.svelte';
	import { asksPlainHttp, canConfirm, connectionProblem, errorText, formBody, pickModel, whatIsSent } from '$lib/utils/formModel';

	let { dirty = $bindable(false) }: { dirty?: boolean } = $props();
	const id = $props.id();
	const modes: [FormMode, string][] = [['off', 'Off'], ['auto', 'Automatic (your server first, Claude if it fails)'], ['local', 'Local only'], ['claude', 'Claude only']];
	const inputClass = 'w-full text-sm px-3.5 py-2.5 bg-background/50 border border-border/60 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary/50 transition-all shadow-sm';
	let status = $state<FormModelStatus | null>(null);
	let loading = $state(true);
	let loadError = $state('');
	let error = $state('');
	let success = $state('');
	let busy = $state<'save' | 'test' | null>(null);
	let mode = $state<FormMode | null>(null);
	let shownFor = $state<FormMode | null>(null);
	let url = $state('');
	let model = $state('');
	let plainHttpOk = $state(false);
	let baseline = $state('');
	let result = $state<FormModelTestResult | null>(null);
	const keepsHiddenUrl = $derived(Boolean(status?.url_hidden && !url.trim()));
	const shown = $derived(whatIsSent(mode, status?.what_is_sent));
	const formState = $derived({ mode, shownFor, shown, url, keepsHiddenUrl, hiddenPlainHttp: Boolean(status?.url_plain_http), model, plainHttpOk });
	const fields = $derived(JSON.stringify({ mode, url, model, plainHttpOk }));
	const problem = $derived(status ? status.warning ?? connectionProblem(status) : null);
	let models = $state<string[]>([]);
	let modelsError = $state('');
	let modelsFor = '';
	const local = $derived(mode === 'auto' || mode === 'local');
	// Also on a change of mode and after loading; a typed address is asked when its field is left.
	$effect(() => { if (local) untrack(() => void loadModels()); });
	async function loadModels() {
		const kept = keepsHiddenUrl;
		const address = url.trim();
		if ((!kept && !address) || (asksPlainHttp(formState) && !plainHttpOk)) return;
		const body = JSON.stringify({ ...(kept ? {} : { url: address }), plain_http_ok: plainHttpOk });
		if (body === modelsFor) return;
		modelsFor = body;
		models = []; modelsError = '';
		try {
			const found = await apiFetch<{ models: string[]; error: string | null }>('/api/form-model/models', { method: 'POST', body });
			if (body !== modelsFor) return;
			models = found.models;
			modelsError = found.error ?? '';
			if (models.length) model = pickModel(models, model);
		} catch (e) {
			if (body === modelsFor) modelsError = errorText(e);
		}
		// A failed question is asked again next time.
		if (body === modelsFor && !models.length) modelsFor = '';
	}
	$effect(() => { dirty = Boolean(status && fields !== baseline); });
	$effect(() => { void fields; result = null; });
	// Effects run after the disclosure for this selection has reached the DOM.
	$effect(() => { shownFor = shown.length ? mode : null; });

	function date(value: string) {
		return new Date(/(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`).toLocaleString();
	}
	function accept(value: FormModelStatus) {
		status = value;
		mode = value.confirmed_at === null ? null : value.mode;
		url = value.url ?? '';
		model = value.model;
		plainHttpOk = value.plain_http_ok;
		baseline = JSON.stringify({ mode, url, model, plainHttpOk });
	}
	function changed() { error = ''; success = ''; result = null; }
	async function load() {
		loading = true;
		loadError = '';
		try { accept(await apiFetch<FormModelStatus>('/api/form-model')); }
		catch (e) { loadError = errorText(e); }
		finally { loading = false; }
	}
	async function request(action: 'save' | 'test') {
		if (busy || !canConfirm(formState)) return;
		busy = action;
		error = ''; success = ''; result = null;
		try {
			const body = JSON.stringify(formBody(formState));
			if (action === 'save') {
				accept(await apiFetch<FormModelStatus>('/api/form-model', { method: 'PUT', body }));
				success = status?.warning ? 'Saved, but see the warning above.' : 'Form model confirmed and saved.';
			} else {
				result = await apiFetch<FormModelTestResult>('/api/form-model/test', { method: 'POST', body });
			}
		} catch (e) { error = errorText(e); }
		finally { busy = null; }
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
{:else if status}
	<form onsubmit={(e) => { e.preventDefault(); request('save'); }} class="space-y-6">
		<div class="bg-card/40 border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm space-y-6">
			<div class="space-y-2">
				<h2 class="text-xl font-semibold font-heading">Form model</h2>
				<p class="text-sm text-muted-foreground">The model that reads application forms and chooses each step. It never presses the employer's send button: you do, unless you switched on Autopilot.</p>
				<p class="text-sm">{#if status.confirmed_at === null}Nothing chosen yet: the form model is off.{:else}Current mode: {modes.find(([value]) => value === status?.mode)?.[1]}. Chosen {date(status.confirmed_at)}.{/if}</p>
				{#if problem}<p role="alert" class="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm">{problem}</p>{/if}
				{#if (mode === 'auto' || mode === 'claude') && !status.claude_available}<p class="text-sm text-muted-foreground">Claude Code is not installed on this computer.</p>{/if}
			</div>
			<fieldset disabled={busy !== null} class="space-y-3">
				<legend class="mb-2 text-sm font-medium">Choose a mode</legend>
				{#each modes as [value, label]}
					<label class="flex items-start gap-3 p-3 rounded-xl border border-border/60 bg-background/50 text-sm">
						<input type="radio" name={`${id}-mode`} value={value} bind:group={mode} onchange={changed} class="mt-1 accent-primary" />
						<span>{label}</span>
					</label>
				{/each}
			</fieldset>
			{#if mode === 'auto' || mode === 'local'}
				<fieldset disabled={busy !== null} class="space-y-4">
					<legend class="mb-3 text-sm font-medium">Your server</legend>
					<div class="space-y-1.5">
						<label for={`${id}-url`} class="text-sm font-medium">Server address</label>
						<input id={`${id}-url`} type="text" inputmode="url" placeholder="https://models.example.test/v1" maxlength="2048" bind:value={url} oninput={() => { plainHttpOk = false; models = []; modelsFor = ''; changed(); }} onchange={loadModels} class={inputClass} />
						{#if status.url_hidden}<p class="text-xs text-muted-foreground">An address is saved. It is shown only when you open JobPilot on its own computer. Leave this empty to keep it.</p>{/if}
					</div>
					<div class="space-y-1.5">
						<label for={`${id}-model`} class="text-sm font-medium">Model name</label>
						{#if models.length}
							<select id={`${id}-model`} bind:value={model} onchange={changed} class={inputClass}>
								<option value="" disabled>Choose a model of your server</option>
								{#each models as name}<option value={name}>{name}</option>{/each}
							</select>
						{:else}
							<input id={`${id}-model`} type="text" maxlength="200" bind:value={model} oninput={changed} class={inputClass} />
							{#if modelsError}<p class="text-xs text-muted-foreground">The list of models could not be read: {modelsError}</p>{/if}
						{/if}
					</div>
					<p class="text-xs text-muted-foreground">{status.key_set ? 'A key is set.' : 'No key is set.'} The key is read from FORM_MODEL_API_KEY in .env and is never shown here.</p>
					{#if asksPlainHttp(formState)}
						<label class="flex items-start gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-sm">
							<input type="checkbox" bind:checked={plainHttpOk} onchange={() => { changed(); void loadModels(); }} class="mt-1 accent-primary" />
							<span>{keepsHiddenUrl ? 'The saved address uses plain HTTP outside a private encrypted network. Anyone on the way can read your form data, screenshots and answers. Send them anyway.' : 'This address uses plain HTTP outside a private encrypted network. Anyone on the way can read your form data, screenshots and answers. Send them anyway.'}</span>
						</label>
					{/if}
				</fieldset>
			{/if}
		</div>
		<div class="space-y-3 text-sm">
			<h3 class="font-heading font-semibold">What is sent</h3>
			{#if shown.length}<ul class="list-disc space-y-2 pl-5">{#each shown as text}<li>{text}</li>{/each}</ul>{:else}<p class="text-muted-foreground">{mode ? 'Nothing can be confirmed until JobPilot provides the text for the chosen mode.' : 'Choose a mode to see what is sent.'}</p>{/if}
		</div>
		{#if keepsHiddenUrl && (mode === 'auto' || mode === 'local')}<p class="text-sm rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">The data goes to the saved server address, which is not shown here. To check it, open JobPilot on its own computer, or type the address again above.</p>{/if}
		<div class="flex flex-wrap gap-3">
			{#if mode && mode !== 'off'}<button type="button" disabled={busy !== null || !canConfirm(formState)} onclick={() => request('test')} class="text-sm font-medium px-4 py-2.5 rounded-lg border border-border/60 hover:bg-accent disabled:opacity-50">{busy === 'test' ? 'Testing…' : 'Test with an invented form'}</button>{/if}
			<button type="submit" disabled={busy !== null || !canConfirm(formState)} class="text-sm font-medium px-5 py-2.5 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 shadow-sm disabled:opacity-50">{busy === 'save' ? 'Saving…' : 'Confirm and save'}</button>
		</div>
		{#if mode && mode !== 'off'}<p class="text-xs text-muted-foreground">The test sends an invented page only.</p>{/if}
		{#if error}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{error}</p>{/if}
		{#if success}<p role="status" class="text-sm">{success}</p>{/if}
		{#if result}
			<div role={result.ok ? 'status' : 'alert'} class="rounded-xl border border-border/50 p-4 text-sm">
				<ul class="space-y-2">{#each result.results as item}<li class="break-words">{item.provider}: {item.model} — {item.ok ? 'OK' : item.error || 'The test failed.'} ({item.seconds} seconds)</li>{/each}</ul>
			</div>
		{/if}
	</form>
	<div class="mt-6"><ModelUse /></div>
{/if}
