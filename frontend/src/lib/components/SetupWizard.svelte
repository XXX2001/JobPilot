<script lang="ts">
	import { errorText } from '$lib/utils/formModel';
	import CriteriaTab from '$lib/components/settings/CriteriaTab.svelte';
	import FormModelTab from '$lib/components/settings/FormModelTab.svelte';
	import BrowserLogins from '$lib/components/BrowserLogins.svelte';
	import { createEventDispatcher } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { CheckCircle2, AlertCircle, Upload, ArrowRight, X } from 'lucide-svelte';
	import type { SetupStatus } from '$lib/types/api';
	import { focusTrap } from '$lib/utils/focusTrap';
	import { Button, Chip, Notice } from '$lib/components/ui';

	let { status }: { status: SetupStatus } = $props();

	const dispatch = createEventDispatcher<{ close: void; complete: void }>();

	function close() {
		dispatch('close');
	}

	function onBackdropClick(e: MouseEvent) {
		if (e.target === e.currentTarget) close();
	}

	function onKeydown(e: KeyboardEvent) {
		if (e.key === 'Escape') {
			e.preventDefault();
			close();
		}
	}

	let step = $state(1);
	let criteriaVisited = $state(false);
	let formModelVisited = $state(false);
	let criteriaDirty = $state(false);
	let formModelDirty = $state(false);
	$effect(() => {
		if (step === 4) criteriaVisited = true;
		if (step === 5) formModelVisited = true;
	});
	let keywords = $state<string[]>([]);
	let keywordInput = $state('');
	let cvUploading = $state(false);
	let cvDone = $derived(status.base_cv_uploaded);
	let error = $state('');

	const envSnippet = `# .env file (project root). No AI key needed when Claude Code or Codex is installed.
# Optional: key of your own form-model server (its address is set in the app)
FORM_MODEL_API_KEY=`;

	async function handleCvUpload(e: Event) {
		const file = (e.target as HTMLInputElement).files?.[0];
		if (!file) return;
		cvUploading = true;
		error = '';
		try {
			const fd = new FormData();
			fd.append('file', file, file.name);

			const result = await apiFetch<{ path: string; filename: string; size_bytes: number }>(
				'/api/settings/profile/cv-upload',
				{ method: 'POST', body: fd }
			);
			cvDone = true;
			error = '';
			void result; // path available if needed for display
		} catch (e: any) {
			error = errorText(e);
		} finally {
			cvUploading = false;
		}
	}

	async function saveKeywords() {
		if (keywords.length > 0) {
			try {
				await apiFetch('/api/settings/search', {
					method: 'PUT',
					body: JSON.stringify({ keywords: { include: keywords } })
				});
			} catch {
				// non-critical
			}
		}
		dispatch('complete');
	}

	function addKeyword() {
		const kw = keywordInput.trim();
		if (kw && !keywords.includes(kw)) {
			keywords = [...keywords, kw];
		}
		keywordInput = '';
	}

	const steps = [
		{ n: 1, label: 'AI & keys' },
		{ n: 2, label: 'CV Template' },
		{ n: 3, label: 'Keywords' },
		{ n: 4, label: 'Criteria' },
		{ n: 5, label: 'Form model' },
		{ n: 6, label: 'Accounts' }
	];
</script>

<svelte:window onkeydown={onKeydown} />

<!-- Modal overlay -->
<!-- svelte-ignore a11y_click_events_have_key_events -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div
	class="fixed inset-0 z-50 flex items-end justify-center bg-black/60 md:items-center md:p-6"
	onclick={onBackdropClick}
>
	<div
		class="flex max-h-[92dvh] w-full flex-col overflow-hidden rounded-t-card bg-card shadow-2xl md:max-w-2xl md:rounded-card"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-labelledby="setup-wizard-title"
		use:focusTrap
	>
		<!-- Header -->
		<div class="flex shrink-0 items-center gap-3 py-4 pl-6 pr-4">
			<div class="min-w-0 flex-1">
				<h2 id="setup-wizard-title" class="text-xl font-semibold">Set up JobPilot</h2>
			</div>
			<Button icon={X} aria-label="Close setup wizard" onclick={close} />
		</div>

		<!-- Progress -->
		<div class="shrink-0 px-6 pb-2">
			<div class="flex items-center gap-2">
				{#each steps as s, i}
					<div class="flex min-w-0 items-center gap-1 flex-1">
						<div class="flex items-center gap-1 min-w-0">
							<div class="h-7 w-7 shrink-0 rounded-full flex items-center justify-center text-xs font-semibold {step === s.n
								? 'bg-primary text-primary-foreground'
								: step > s.n
								? 'bg-green-500/15 text-green-400'
								: 'bg-muted text-muted-foreground'}">
								{#if step > s.n}
									<CheckCircle2 size={12} />
								{:else}
									{s.n}
								{/if}
							</div>
							<span class="hidden sm:inline text-xs {step === s.n ? 'text-foreground font-medium' : 'text-muted-foreground'}">{s.label}</span>
						</div>
						{#if i < steps.length - 1}
							<div class="flex-1"></div>
						{/if}
					</div>
				{/each}
			</div>
			<p class="mt-2 text-xs font-medium sm:hidden">{steps[step - 1].label}</p>
		</div>

		<!-- Step content -->
		<div class="min-h-0 overflow-y-auto px-6 py-3">
			{#if error}
				<div class="mb-4"><Notice kind="bad">{error}</Notice></div>
			{/if}

			{#if step === 1}
				<!-- Step 1: API Keys -->
				<div class="space-y-4">
					<p class="text-sm text-muted-foreground">
						JobPilot writes with your logged-in Claude Code or Codex CLI, so no AI key is needed. Optional keys go in a <code class="bg-muted px-1 rounded">.env</code> file at the project root.
					</p>

					<div class="space-y-2">
						<div class="flex items-center gap-2 text-sm">
							{#if status.llm_key_set}
								<CheckCircle2 size={13} class="text-green-500" />
								<span>Writing model found (Claude Code, Codex or an AI key)</span>
							{:else}
								<AlertCircle size={13} class="text-yellow-500" />
								<span class="text-muted-foreground">No writing model: install and log in to Claude Code or Codex</span>
							{/if}
						</div>
					</div>

					{#if !status.llm_key_set}
						<div>
							<p class="text-sm text-muted-foreground mb-2">Copy this snippet to your <code class="bg-muted px-1 rounded">.env</code> file:</p>
							<pre class="text-xs font-mono bg-muted p-3 rounded-[14px] overflow-x-auto text-muted-foreground leading-relaxed">{envSnippet}</pre>
						</div>
					{/if}
				</div>

			{:else if step === 2}
				<!-- Step 2: CV Upload -->
				<div class="space-y-4">
					<p class="text-sm text-muted-foreground">
						Upload your base LaTeX CV. JobPilot will surgically tailor it for each job using <code class="bg-muted px-1 rounded">%%JOBPILOT:marker%%</code> zones.
					</p>

					{#if cvDone}
						<div role="status" class="flex items-center gap-2 rounded-[14px] bg-green-500/15 p-3 text-sm text-green-400">
							<CheckCircle2 size={13} />
							CV template uploaded.
						</div>
					{:else}
						<label class="relative block cursor-pointer rounded-[22px] bg-press p-6 text-center transition-colors hover:bg-muted focus-within:outline focus-within:outline-2 focus-within:outline-primary">
							<input type="file" accept=".tex,.cls,.pdf,.docx" onchange={handleCvUpload} class="sr-only" />
							<div class="flex flex-col items-center gap-2">
								<Upload size={24} class="text-muted-foreground" />
								{#if cvUploading}
									<p class="text-sm text-muted-foreground">Uploading / converting…</p>
								{:else}
									<p class="text-sm font-medium">Click to upload your CV (.tex, .pdf or .docx)</p>
									<p class="text-xs text-muted-foreground">PDF/DOCX are converted to LaTeX with your LLM (may take a moment).</p>
								{/if}
							</div>
						</label>
					{/if}
				</div>

			{:else if step === 3}
				<!-- Step 3: Keywords -->
				<div class="space-y-4">
					<p class="text-sm text-muted-foreground">
						Enter your target job titles or keywords. You can change these anytime in Settings.
					</p>
					<div class="space-y-2">
						<label for="setup-keywords" class="text-sm font-medium">Keywords</label>
						<div class="field flex h-auto min-h-11 flex-wrap items-center gap-2 py-2">
							{#each keywords as kw}
								<Chip>
									{kw}
									<button type="button" aria-label={`Remove ${kw}`} onclick={() => (keywords = keywords.filter((k) => k !== kw))} class="-my-2 -mr-2 grid h-11 w-9 place-items-center hover:text-red-400">×</button>
								</Chip>
							{/each}
							<input
								id="setup-keywords"
								type="text"
								placeholder="ex. Ingénieur logiciel, Python…"
								bind:value={keywordInput}
								onkeydown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addKeyword(); } }}
								class="min-h-9 min-w-32 flex-1 bg-transparent text-sm focus:outline-none placeholder:text-muted-foreground"
							/>
						</div>
						<p class="text-xs text-muted-foreground">Press Enter to add each keyword.</p>
					</div>
				</div>
			{:else if step === 6}
				<BrowserLogins />
			{/if}
			{#if criteriaVisited}<div hidden={step !== 4}><CriteriaTab bind:dirty={criteriaDirty} /></div>{/if}
			{#if formModelVisited}<div hidden={step !== 5}><FormModelTab bind:dirty={formModelDirty} /></div>{/if}
		</div>

		<!-- Footer -->
		<div class="shrink-0 px-6 pb-2 text-xs text-muted-foreground" role="status">
			{#if criteriaDirty}<p>Criteria not saved yet.</p>{/if}
			{#if formModelDirty}<p>Form model not confirmed yet.</p>{/if}
		</div>
		<div class="flex shrink-0 flex-wrap items-center justify-between gap-2.5 px-6 pb-6 pt-1">
			<Button kind="quiet" onclick={close}>Skip for now</Button>
			<div class="flex items-center gap-2.5">
				{#if step > 1}
					<Button onclick={() => (step -= 1)}>Back</Button>
				{/if}
				{#if step < 6}
					<Button kind="primary" onclick={() => (step += 1)}>Next <ArrowRight size={16} aria-hidden="true" /></Button>
				{:else}
					<Button kind="primary" icon={CheckCircle2} onclick={saveKeywords}>Finish Setup</Button>
				{/if}
			</div>
		</div>
	</div>
</div>
