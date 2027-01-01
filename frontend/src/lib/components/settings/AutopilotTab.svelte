<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { AutopilotStage, AutopilotStatus } from '$lib/types/assist';
	import { LEVELS, OPTIONS, disclosure, formOf, newlyAllowed, shownLevel, stateText, withLevel, type AutopilotForm } from '$lib/utils/autopilot';
	import { errorText } from '$lib/utils/formModel';

	const id = $props.id();
	const box = 'flex items-start gap-3 p-3 rounded-xl border border-border/60 bg-background/50 text-sm';
	const secondary = 'text-sm font-medium px-4 py-2.5 rounded-lg border border-border/60 hover:bg-accent disabled:opacity-50';
	let status = $state<AutopilotStatus | null>(null);
	let form = $state<AutopilotForm | null>(null);
	let read = $state(false);
	let busy = $state(false);
	let error = $state('');
	let success = $state('');
	const more = $derived(form && status ? newlyAllowed(form, status) : []);
	const asked = $derived(status && more.length ? disclosure(more, status) : []);
	const level = $derived(form && status ? shownLevel(form, status) : null);
	const changed = $derived(Boolean(form && status && (!status.chosen && status.source !== 'run' || JSON.stringify(form) !== JSON.stringify(formOf(status)))));

	function accept(value: AutopilotStatus) {
		status = value;
		form = formOf(value);
		read = false;
	}
	/** Another choice is another text: the owner reads it again. */
	function edited() { read = false; error = ''; success = ''; }
	function choose(next: AutopilotStage) {
		if (!form || !status) return;
		// A run started with autopilot has no stored switch to turn off: stop it at once.
		if (next === 'off' && status.source === 'run') { stop(); return; }
		form = withLevel(form, next, status);
		edited();
	}
	async function run(action: () => Promise<AutopilotStatus>, done: string) {
		if (busy) return;
		busy = true;
		error = ''; success = '';
		try { accept(await action()); success = done; }
		catch (e) { error = errorText(e); }
		finally { busy = false; }
	}
	const load = () => run(() => apiFetch<AutopilotStatus>('/api/autopilot'), '');
	const put = (body: AutopilotForm, confirm: boolean) =>
		apiFetch<AutopilotStatus>('/api/autopilot', { method: 'PUT', body: JSON.stringify({ ...body, confirm,
			// A run started with autopilot keeps its level: only its options and hours are saved.
			stage: status?.source === 'run' && body.stage !== 'off' ? null : body.stage }) });
	const save = () => form && run(() => put(form!, more.length > 0 && read), 'Saved.');
	const stop = () => status && run(() => put({ ...formOf(status!), enabled: false, stage: 'off' }, false), 'Automation is off.');
	const pause = (paused: boolean) => run(
		() => apiFetch<AutopilotStatus>('/api/autopilot/pause', { method: 'POST', body: JSON.stringify({ paused }) }),
		paused ? 'Paused. A form that is being filled goes to you.' : 'Autopilot goes on.');
	onMount(load);
</script>

{#if !status || !form}
	{#if error}
		<div role="alert" class="rounded-xl border border-destructive/30 bg-destructive/10 p-4 text-sm">
			<p>{error}</p><button type="button" onclick={load} class="mt-3 rounded-lg border border-border px-4 py-2 hover:bg-accent">Retry</button>
		</div>
	{:else}<p class="text-sm text-muted-foreground">Loading…</p>{/if}
{:else}
	<form onsubmit={(e) => { e.preventDefault(); save(); }} class="space-y-6">
		<div class="bg-card border border-border/50 rounded-2xl p-4 sm:p-6 shadow-sm space-y-6">
			<div class="space-y-3">
				<h2 class="text-xl font-semibold">Automation</h2>
				<p class="text-sm">{stateText(status)}</p>
				{#if status.stage !== 'off'}
					<div class="flex flex-wrap gap-3">
						{#if status.stage === 'prepare' || status.stage === 'send'}
							<button type="button" disabled={busy} onclick={() => pause(!status!.paused)} class={secondary}>{status.paused ? 'Resume' : 'Pause'}</button>
						{/if}
						<button type="button" disabled={busy} onclick={stop} class={secondary}>Switch off</button>
					</div>
				{/if}
			</div>
			<fieldset disabled={busy}>
				<legend class="mb-2 text-sm font-medium">Level of automation</legend>
				<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
					{#each LEVELS as [name, label, about]}
						<button type="button" aria-pressed={level === name} disabled={busy || (status.source === 'run' && (name === 'find' || name === 'prepare'))} onclick={() => choose(name)}
							class="flex flex-col rounded-xl border p-3 text-left text-sm disabled:opacity-50 {level === name ? 'border-primary bg-primary/10' : 'border-border/60 bg-background/50 hover:bg-accent'}">
							<span class="block font-semibold">{label}</span>
							<span class="mt-1 block text-xs text-muted-foreground">{about}</span>
						</button>
					{/each}
				</div>
				<p aria-live="polite" class="mt-2 text-sm">
					{#if level === 'send' && OPTIONS.some(([name]) => !form?.[name])}Some options under Advanced are off: forms that need them are not sent.{/if}
					{#if more.length}Read "What you allow" below, then confirm and save.{/if}
				</p>
			</fieldset>
			<details>
				<summary class="cursor-pointer text-sm font-medium">Advanced</summary>
				<fieldset disabled={busy} class="mt-3 space-y-3">
					<legend class="mb-2 text-sm font-medium">What JobPilot may do at the Send level</legend>
					{#each OPTIONS as [name, label]}
						<label class={box}>
							<input type="checkbox" bind:checked={form[name]} onchange={edited} class="mt-1 accent-primary" />
							<span>{label}</span>
						</label>
					{/each}
				</fieldset>
			</details>
			<fieldset disabled={busy} class="flex flex-wrap items-end gap-4 text-sm">
				<legend class="mb-2 font-medium">Active hours, in local time</legend>
				<label for="{id}-from">From <input id="{id}-from" type="time" required bind:value={form.active_from} onchange={edited} class="ml-2 rounded-lg border border-border/60 bg-background/50 px-3 py-2" /></label>
				<label for="{id}-until">until <input id="{id}-until" type="time" required bind:value={form.active_until} onchange={edited} class="ml-2 rounded-lg border border-border/60 bg-background/50 px-3 py-2" /></label>
				<p class="basis-full text-xs text-muted-foreground">Each day starts up to 45 minutes later. The daily limit is set in Search.</p>
			</fieldset>
		</div>
		{#if more.length}
			<div class="space-y-3 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-sm">
				<h3 class="font-semibold">What you allow</h3>
				{#if asked}
					<ul class="list-disc space-y-2 pl-5">{#each asked as text}<li>{text}</li>{/each}</ul>
					<label class="flex items-start gap-3 font-medium">
						<input type="checkbox" bind:checked={read} disabled={busy} class="mt-1 accent-primary" />
						<span>I have read this. JobPilot may do it in my name.</span>
					</label>
				{:else}<p role="alert">JobPilot did not provide the text to confirm.</p>{/if}
			</div>
		{/if}
		<button type="submit" disabled={busy || !changed || (more.length > 0 && !(read && asked))} class="text-sm font-medium px-5 py-2.5 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 shadow-sm disabled:opacity-50">{more.length ? 'Confirm and save' : 'Save'}</button>
		{#if error}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{error}</p>{/if}
		{#if success}<p role="status" class="text-sm">{success}</p>{/if}
	</form>
{/if}
