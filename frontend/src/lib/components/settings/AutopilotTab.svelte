<script lang="ts">
	import { onMount } from 'svelte';
	import { Button, Card, Fold, Loading, Notice } from '$lib/components/ui';
	import { apiFetch } from '$lib/api';
	import type { AutopilotStage, AutopilotStatus } from '$lib/types/assist';
	import { LEVELS, OPTIONS, disclosure, formOf, newlyAllowed, shownLevel, stateText, withLevel, type AutopilotForm } from '$lib/utils/autopilot';
	import { errorText } from '$lib/utils/formModel';

	const id = $props.id();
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
	<Card title="Automation">
		{#if error}
			<Notice kind="bad">{error}</Notice>
			<div><Button onclick={load}>Retry</Button></div>
		{:else}<Loading rows={2} />{/if}
	</Card>
{:else}
	<form onsubmit={(e) => { e.preventDefault(); save(); }}>
		<Card title="Automation">
			{#snippet actions()}
				{#if status && status.stage !== 'off'}
					{#if status.stage === 'prepare' || status.stage === 'send'}
						<Button disabled={busy} onclick={() => pause(!status!.paused)}>{status.paused ? 'Resume' : 'Pause'}</Button>
					{/if}
					<Button disabled={busy} onclick={stop}>Switch off</Button>
				{/if}
			{/snippet}
			<p class="max-w-[72ch] text-base">{stateText(status)}</p>
			<fieldset disabled={busy} class="min-w-0">
				<legend class="mb-2 text-sm font-medium">Level of automation</legend>
				<div class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
					{#each LEVELS as [name, label, about]}
						<button type="button" aria-pressed={level === name} disabled={busy || (status.source === 'run' && (name === 'find' || name === 'prepare'))} onclick={() => choose(name)}
							class="flex flex-col gap-1 rounded-[18px] p-4 text-left transition-colors disabled:opacity-50 {level === name ? 'bg-primary/15 ring-2 ring-inset ring-primary' : 'bg-press hover:bg-muted'}">
							<span class="text-base font-semibold {level === name ? 'text-primary' : ''}">{label}</span>
							<span class="text-xs text-muted-foreground">{about}</span>
						</button>
					{/each}
				</div>
				<p aria-live="polite" class="mt-2 text-sm">
					{#if level === 'send' && OPTIONS.some(([name]) => !form?.[name])}Some options under Advanced are off: forms that need them are not sent.{/if}
					{#if more.length}Read "What you allow" below, then confirm and save.{/if}
				</p>
			</fieldset>
			<fieldset disabled={busy} class="min-w-0">
				<legend class="mb-2 text-sm font-medium">Active hours, in local time</legend>
				<div class="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
					<label for="{id}-from" class="flex items-center gap-2">From <input id="{id}-from" type="time" required bind:value={form.active_from} onchange={edited} class="field !w-auto" /></label>
					<label for="{id}-until" class="flex items-center gap-2">until <input id="{id}-until" type="time" required bind:value={form.active_until} onchange={edited} class="field !w-auto" /></label>
				</div>
				<p class="mt-2 text-xs text-muted-foreground">Each day starts up to 45 minutes later. The daily limit is set in Search.</p>
			</fieldset>
			<Fold label="Advanced">
				<fieldset disabled={busy}>
					<legend class="mb-1 text-sm font-medium">What JobPilot may do at the Send level</legend>
					{#each OPTIONS as [name, label]}
						<label class="flex min-h-11 items-center gap-3 text-sm">
							<input type="checkbox" bind:checked={form[name]} onchange={edited} class="check" />
							<span>{label}</span>
						</label>
					{/each}
				</fieldset>
			</Fold>
		{#if more.length}
			<div class="flex flex-col gap-3 rounded-[18px] bg-amber-500/10 p-4 text-sm">
				<h3 class="text-[17px] font-semibold">What you allow</h3>
				{#if asked}
					<ul class="max-w-[72ch] list-disc space-y-2 pl-5">{#each asked as text}<li>{text}</li>{/each}</ul>
					<label class="flex min-h-11 items-center gap-3 font-medium">
						<input type="checkbox" bind:checked={read} disabled={busy} class="check" />
						<span>I have read this. JobPilot may do it in my name.</span>
					</label>
				{:else}<p role="alert">JobPilot did not provide the text to confirm.</p>{/if}
			</div>
		{/if}
		{#if error}<Notice kind="bad">{error}</Notice>{/if}
		{#if success}<Notice kind="good">{success}</Notice>{/if}
		<div><Button type="submit" kind="primary" disabled={busy || !changed || (more.length > 0 && !(read && asked))}>{more.length ? 'Confirm and save' : 'Save'}</Button></div>
		</Card>
	</form>
{/if}
