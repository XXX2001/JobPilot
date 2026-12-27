<script lang="ts">
	import CriteriaTab from '$lib/components/settings/CriteriaTab.svelte';
	import FormModelTab from '$lib/components/settings/FormModelTab.svelte';
	import BrowserLogins from '$lib/components/BrowserLogins.svelte';
	import { createEventDispatcher } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { CheckCircle2, AlertCircle, Upload, ArrowRight, X } from 'lucide-svelte';
	import type { SetupStatus } from '$lib/types/api';
	import { focusTrap } from '$lib/utils/focusTrap';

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
FORM_MODEL_API_KEY=
ADZUNA_APP_ID=your_adzuna_app_id
ADZUNA_APP_KEY=your_adzuna_app_key`;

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
			error = e.message ?? 'Upload failed';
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
	class="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center z-50 p-4"
	onclick={onBackdropClick}
>
	<div
		class="bg-card border border-border rounded-xl shadow-2xl w-full max-w-2xl max-h-[calc(100dvh-2rem)] flex flex-col overflow-hidden"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-labelledby="setup-wizard-title"
		use:focusTrap
	>
		<!-- Header -->
		<div class="shrink-0 p-5 border-b border-border flex items-center gap-3">
			<div class="flex-1">
				<h2 id="setup-wizard-title" class="font-semibold">Welcome to JobPilot</h2>
				<p class="text-xs text-muted-foreground mt-0.5">Complete setup to start applying</p>
			</div>
			<button
				onclick={close}
				aria-label="Close setup wizard"
				class="text-muted-foreground hover:text-foreground transition-colors"
			>
				<X size={16} />
			</button>
		</div>

		<!-- Progress -->
		<div class="shrink-0 px-4 sm:px-5 pt-4 pb-2">
			<div class="flex items-center gap-2">
				{#each steps as s, i}
					<div class="flex min-w-0 items-center gap-1 flex-1">
						<div class="flex items-center gap-1 min-w-0">
							<div class="w-6 h-6 shrink-0 rounded-full flex items-center justify-center text-xs font-medium {step === s.n
								? 'bg-primary text-primary-foreground'
								: step > s.n
								? 'bg-green-500/20 text-green-400'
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
							<div class="flex-1 h-px bg-border mx-1"></div>
						{/if}
					</div>
				{/each}
			</div>
			<p class="mt-2 text-xs font-medium sm:hidden">{steps[step - 1].label}</p>
		</div>

		<!-- Step content -->
		<div class="min-h-0 overflow-y-auto p-4 sm:p-5">
			{#if error}
				<div role="alert" class="flex items-center gap-2 text-xs text-red-400 bg-red-500/10 border border-red-500/20 rounded-md px-3 py-2 mb-4">
					<AlertCircle size={12} />{error}
				</div>
			{/if}

			{#if step === 1}
				<!-- Step 1: API Keys -->
				<div class="space-y-4">
					<p class="text-sm text-muted-foreground">
						JobPilot writes with your logged-in Claude Code or Codex CLI, so no AI key is needed. Optional keys go in a <code class="bg-muted px-1 rounded">.env</code> file at the project root.
					</p>

					<div class="space-y-2">
						<div class="flex items-center gap-2 text-xs">
							{#if status.llm_key_set}
								<CheckCircle2 size={13} class="text-green-500" />
								<span>Writing model found (Claude Code, Codex or an AI key)</span>
							{:else}
								<AlertCircle size={13} class="text-yellow-500" />
								<span class="text-muted-foreground">No writing model: install and log in to Claude Code or Codex</span>
							{/if}
						</div>
						<div class="flex items-center gap-2 text-xs">
							{#if status.adzuna_key_set}
								<CheckCircle2 size={13} class="text-green-500" />
								<span>Adzuna keys set</span>
							{:else}
								<AlertCircle size={13} class="text-yellow-500" />
								<span class="text-muted-foreground">Adzuna keys missing</span>
							{/if}
						</div>
					</div>

					{#if !status.llm_key_set || !status.adzuna_key_set}
						<div>
							<p class="text-xs text-muted-foreground mb-2">Copy this snippet to your <code class="bg-muted px-1 rounded">.env</code> file:</p>
							<pre class="text-xs font-mono bg-muted p-3 rounded-lg overflow-x-auto text-muted-foreground leading-relaxed">{envSnippet}</pre>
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
						<div role="status" class="flex items-center gap-2 p-3 bg-green-500/10 border border-green-500/20 rounded-lg text-xs text-green-400">
							<CheckCircle2 size={13} />
							CV template uploaded.
						</div>
					{:else}
						<label class="block border-2 border-dashed border-border rounded-lg p-6 text-center cursor-pointer hover:border-primary/50 transition-colors relative">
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
						<div class="flex flex-wrap gap-1.5 p-2 bg-background border border-border rounded-md min-h-[38px]">
							{#each keywords as kw}
								<span class="flex items-center gap-1 text-xs bg-primary/10 text-primary px-2 py-0.5 rounded-full">
									{kw}
									<button aria-label={`Remove ${kw}`} onclick={() => (keywords = keywords.filter((k) => k !== kw))} class="hover:text-red-400">×</button>
								</span>
							{/each}
							<input
								id="setup-keywords"
								type="text"
								placeholder="ex. Ingénieur logiciel, Python…"
								bind:value={keywordInput}
								onkeydown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addKeyword(); } }}
								class="flex-1 min-w-32 bg-transparent text-xs focus:outline-none placeholder:text-muted-foreground/60"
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
		<div class="shrink-0 px-5 pb-2 text-xs text-muted-foreground" role="status">
			{#if criteriaDirty}<p>Criteria not saved yet.</p>{/if}
			{#if formModelDirty}<p>Form model not confirmed yet.</p>{/if}
		</div>
		<div class="shrink-0 flex items-center justify-between px-5 pb-5">
			<button
				onclick={close}
				class="text-xs text-muted-foreground hover:text-foreground transition-colors"
			>
				Skip for now
			</button>
			<div class="flex items-center gap-2">
				{#if step > 1}
					<button
						onclick={() => (step -= 1)}
						class="text-xs px-3 py-1.5 rounded-md border border-border hover:bg-accent transition-colors"
					>
						Back
					</button>
				{/if}
				{#if step < 6}
					<button
						onclick={() => (step += 1)}
						class="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
					>
						Next <ArrowRight size={12} />
					</button>
				{:else}
					<button
						onclick={saveKeywords}
						class="flex items-center gap-1.5 text-xs px-4 py-1.5 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
					>
						<CheckCircle2 size={12} />
						Finish Setup
					</button>
				{/if}
			</div>
		</div>
	</div>
</div>
