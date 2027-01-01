<script lang="ts">
	import { ApiError, apiFetch } from '$lib/api';
	import { ArrowLeft, CheckCircle2, SkipForward, ExternalLink } from 'lucide-svelte';
	import { Button, Card, Chip, Loading, Rows, Row, Tabs } from '$lib/components/ui';
	import DiffBlock from './DiffBlock.svelte';
	import { register, deregister } from '$lib/utils/hotkeys';
	import type { BindingHandle } from '$lib/utils/hotkeys';
	import { onMount, onDestroy, tick } from 'svelte';
	import type { QueueMatch, DiffEntry } from '$lib/types/api';
	import { applyRequestBody, type ReviewedDocuments } from '$lib/utils/documentSelection';
	import { errorText } from '$lib/utils/formModel';
	import { describeApplyResult, failedApplyChip, type ApplyOutcome, type ApplyResultLike } from '$lib/utils/applyOutcome';

	type ApplyMode = 'auto' | 'manual' | 'skip';
	type Decision = 'approved' | 'base_cv' | 'skip';
	type PanelPhase = 'review' | 'confirm' | 'done';

	let {
		matches,
		modes,
		hotkeysBlocked = false,
		onback,
		oncomplete
	}: {
		matches: QueueMatch[];
		modes: Map<number, ApplyMode>;
		hotkeysBlocked?: boolean;
		onback: () => void;
		oncomplete: () => void;
	} = $props();

	let cursor = $state(0);
	let diffs = $state<Map<number, DiffEntry[]>>(new Map());
	/** W04: the exact document versions shown in the review, per match. */
	let reviewed = $state<Map<number, ReviewedDocuments>>(new Map());
	let diffLoading = $state(false);
	let decisions = $state<Map<number, Decision>>(new Map());
	let running = $state(false);
	type Result = { matchId: number; ok: boolean; msg: string; chip: ApplyOutcome['chip'] | 'Not started' };
	let runResults = $state<Result[]>([]);
	let panelPhase = $state<PanelPhase>('review');
	let cvTab = $state<'diff' | 'pdf'>('diff');
	let letterTab = $state<'diff' | 'pdf'>('diff');

	const current = $derived(matches[cursor]);
	const currentDocs = $derived(current ? reviewed.get(current.id) : undefined);

	let hotkeyHandle: BindingHandle | null = null;

	let panel = $state<HTMLElement | null>(null);
	// The button that led here is gone: the focus goes to the panel, and a key starts from its top.
	$effect(() => {
		void panelPhase;
		void tick().then(() => panel?.focus({ preventScroll: true }));
	});

	onMount(() => {
		// Both queue components register on '/queue'.
		// Guard actions by phase and pause them during application confirmation.
		hotkeyHandle = register('/queue', {
			'1':         { label: 'Approve CV changes',      action: () => { if (!hotkeysBlocked && panelPhase === 'review') decide('approved'); } },
			'2':         { label: 'Use base CV',             action: () => { if (!hotkeysBlocked && panelPhase === 'review') decide('base_cv'); } },
			'3':         { label: 'Skip job',                action: () => { if (!hotkeysBlocked && panelPhase === 'review') decide('skip'); } },
			ArrowLeft:   { label: 'Previous job',              action: () => { if (!hotkeysBlocked && panelPhase === 'review') goBack(); } },
			ArrowRight:  { label: 'Next job (approve changes)', action: () => { if (!hotkeysBlocked && panelPhase === 'review') decide('approved'); } }
		}, { group: 'CV Review' });
	});

	onDestroy(() => {
		if (hotkeyHandle) deregister(hotkeyHandle);
	});

	async function loadDiff(matchId: number) {
		if (diffs.has(matchId)) return;
		diffLoading = true;
		try {
			const data = await apiFetch<{
				diff: DiffEntry[];
				document_id: number;
				letter_document_id: number | null;
			}>(`/api/documents/${matchId}/diff`);
			const d = new Map(diffs);
			d.set(matchId, data.diff ?? []);
			diffs = d;
			setReviewed(matchId, {
				cvDocumentId: data.document_id,
				letterDocumentId: data.letter_document_id ?? null,
				attachLetter: true
			});
		} catch (e) {
			const d = new Map(diffs);
			d.set(matchId, []);
			diffs = d;
			// Only a 404 means "no tailored CV" (the base CV is shown and sent).
			// Any other error leaves what the user saw unknown: block approval (I9).
			const missing = e instanceof ApiError && e.status === 404;
			setReviewed(matchId, {
				cvDocumentId: null,
				letterDocumentId: null,
				attachLetter: false,
				loadFailed: !missing
			});
		} finally {
			diffLoading = false;
		}
	}

	function setReviewed(matchId: number, docs: ReviewedDocuments) {
		const r = new Map(reviewed);
		r.set(matchId, docs);
		reviewed = r;
	}

	$effect(() => {
		if (current) {
			loadDiff(current.id);
			cvTab = 'diff';
			letterTab = 'diff';
		}
	});

	function decide(decision: Decision) {
		const d = new Map(decisions);
		d.set(current.id, decision);
		decisions = d;
		if (cursor < matches.length - 1) {
			cursor++;
		} else {
			panelPhase = 'confirm';
		}
	}

	function goBack() {
		if (cursor > 0) cursor--;
	}

	const approvedMatches = $derived(
		matches.filter((m) => {
			const dec = decisions.get(m.id);
			return dec === 'approved' || dec === 'base_cv';
		})
	);

	async function runApplications() {
		running = true;
		panelPhase = 'done';
		const results: Result[] = [];

		// Skip jobs that were declined in the review
		const skippedMatches = matches.filter((m) => decisions.get(m.id) === 'skip');
		for (const match of skippedMatches) {
			try {
				await apiFetch(`/api/queue/${match.id}/skip`, { method: 'PATCH' });
			} catch {
				// non-critical — continue
			}
		}

		for (const match of approvedMatches) {
			const method = modes.get(match.id) ?? 'manual';
			const decision = decisions.get(match.id) === 'approved' ? 'approved' : 'base_cv';
			const docs = reviewed.get(match.id) ?? { cvDocumentId: null, letterDocumentId: null, attachLetter: false };
			const body = applyRequestBody(method, decision, docs);
			if (body === null) {
				results.push({
					matchId: match.id,
					ok: false,
					chip: 'Not started',
					msg: `${match.job.title} — the tailored CV could not be loaded for review; go back and review it again`
				});
				continue;
			}
			try {
				const res = await apiFetch<ApplyResultLike>(`/api/applications/${match.id}/apply`, {
					method: 'POST',
					body: JSON.stringify(body)
				});
				const outcome = describeApplyResult(res);
				results.push({ matchId: match.id, ok: outcome.ok, chip: outcome.chip, msg: `${match.job.title} — ${outcome.text}` });
			} catch (e) {
				results.push({ matchId: match.id, ok: false, chip: failedApplyChip(e), msg: `${match.job.title} — ${errorText(e)}` });
			}
		}

		runResults = results;
		running = false;
	}
</script>

<div bind:this={panel} tabindex="-1" role="region" aria-label="CV review" class="page outline-none">
	{#if panelPhase === 'review'}
		<div class="flex flex-wrap items-center gap-x-4 gap-y-2">
			<Button icon={ArrowLeft} onclick={onback}>Back to the list</Button>
			<span class="text-sm text-muted-foreground">Reviewing {cursor + 1} of {matches.length}</span>
			<!-- One dot a job; a long run is said in words only. -->
			<div class="flex flex-wrap gap-1.5 {matches.length > 20 ? 'hidden' : ''}" aria-hidden="true">
				{#each matches as m, i (m.id)}
					{@const dec = decisions.get(m.id)}
					<div
						class="h-2 w-2 rounded-full {i === cursor
							? 'bg-primary'
							: dec === 'approved'
								? 'bg-green-500'
								: dec === 'base_cv'
									? 'bg-yellow-500'
									: dec === 'skip'
										? 'bg-muted-foreground/30'
										: 'bg-muted'}"
					></div>
				{/each}
			</div>
		</div>

		<div class="grid items-start gap-5 lg:grid-cols-2">
			<!-- The job -->
			<Card title={current.job.title} sub={[current.job.company, current.job.location].filter(Boolean).join(', ')}>
				{#snippet actions()}
					<Chip tone={current.score >= 80 ? 'good' : current.score >= 60 ? 'warn' : 'bad'}>
						{Math.round(current.score)}%
					</Chip>
				{/snippet}
				<div class="flex flex-wrap items-center gap-2.5">
					<Chip>{modes.get(current.id) === 'auto' ? 'Auto apply' : 'Manual apply'}</Chip>
					<Button kind="quiet" icon={ExternalLink} href={current.job.url} target="_blank" rel="noopener">
						View job
					</Button>
				</div>
				{#if current.job.salary_min || current.job.salary_max}
					<p class="text-sm text-muted-foreground">
						Salary {current.job.salary_min ? `£${current.job.salary_min.toLocaleString()}` : '?'} to
						{current.job.salary_max ? `£${current.job.salary_max.toLocaleString()}` : '?'}
					</p>
				{/if}
				{#if current.job.description}
					<div>
						<h3 class="mb-1.5 text-sm font-semibold">Description</h3>
						<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
						<div
							class="max-h-[420px] max-w-[72ch] overflow-y-auto whitespace-pre-line text-base leading-relaxed [overflow-wrap:anywhere]"
							role="region"
							aria-label="Job description"
							tabindex="0"
						>
							{current.job.description}
						</div>
					</div>
				{/if}
			</Card>

			<!-- The tailored CV -->
			<Card>
				<Tabs
					label="CV view"
					current={cvTab}
					onpick={(id) => (cvTab = id)}
					items={[
						{ id: 'diff', label: 'Diff View' },
						{ id: 'pdf', label: 'PDF Preview' }
					]}
				/>
				{#if cvTab === 'diff'}
					<div class="flex max-h-[640px] flex-col gap-3 overflow-y-auto">
						{#if diffLoading}
							<Loading label="Loading the changes" />
						{:else}
							{#each diffs.get(current.id) ?? [] as entry, i (i)}
								<DiffBlock
									section={entry.section}
									originalText={entry.original_text}
									editedText={entry.edited_text}
									reason={entry.change_description}
								/>
							{:else}
								<p class="text-base">No changes. The base CV will be used as it is.</p>
							{/each}
						{/if}
					</div>
				{:else}
					<iframe
						src="/api/documents/{current.id}/cv/pdf{currentDocs?.cvDocumentId
							? `?document_id=${currentDocs.cvDocumentId}`
							: ''}"
						class="h-[640px] max-h-[70dvh] w-full rounded-[14px] border-0 bg-muted"
						title="Tailored CV PDF"
						onerror={() => (cvTab = 'diff')}
					></iframe>
				{/if}
			</Card>
		</div>

		<div
			class="sticky -bottom-4 z-10 -mx-4 flex flex-wrap items-center gap-2.5 bg-background px-4 py-3 md:-bottom-6 md:-mx-6 md:px-6"
		>
			{#if currentDocs?.letterDocumentId}
				<div class="flex items-center gap-2">
					<label class="flex min-h-11 items-center gap-3 text-sm">
						<input
							type="checkbox"
							class="check"
							checked={currentDocs.attachLetter}
							onchange={(e) => setReviewed(current.id, { ...currentDocs, attachLetter: e.currentTarget.checked })}
						/>
						Attach cover letter
					</label>
					<Button
						kind="quiet"
						href="/api/documents/{current.id}/letter/pdf"
						target="_blank"
						rel="noopener">View letter</Button
					>
				</div>
			{/if}
			<Button icon={ArrowLeft} onclick={goBack} disabled={cursor === 0}>Previous job</Button>
			<div class="hidden flex-1 md:block"></div>
			<Button icon={SkipForward} onclick={() => decide('skip')}>Skip job</Button>
			<Button onclick={() => decide('base_cv')}>Use base CV</Button>
			<Button kind="primary" icon={CheckCircle2} onclick={() => decide('approved')}>Approve changes</Button>
		</div>
	{:else if panelPhase === 'confirm'}
		<Card
			title="Ready to apply"
			sub={`${approvedMatches.length} job${approvedMatches.length !== 1 ? 's' : ''} approved · ${matches.length - approvedMatches.length} skipped`}
		>
			<Rows>
				{#each approvedMatches as match (match.id)}
					<Row
						title={match.job.title}
						sub={match.job.company}
						side={`${decisions.get(match.id) === 'approved' ? 'Tailored CV' : 'Base CV'}, ${modes.get(match.id) === 'auto' ? 'Auto' : 'Manual'}`}
					/>
				{/each}
			</Rows>
			<div class="flex flex-wrap gap-2.5">
				<Button kind="primary" onclick={runApplications}>Run {approvedMatches.length} applications</Button>
				<Button
					icon={ArrowLeft}
					onclick={() => {
						cursor = 0;
						panelPhase = 'review';
					}}
				>
					Back to review
				</Button>
			</div>
		</Card>
	{:else if panelPhase === 'done'}
		<Card
			title={running ? 'Applying…' : 'Done'}
			sub={running
				? 'Applications are being processed.'
				: `${runResults.filter((r) => r.ok).length} started successfully.`}
		>
			{#if runResults.length > 0}
				<Rows>
					{#each runResults as r (r.matchId)}
						<Row title={r.msg}>
							{#snippet side()}
								<Chip tone={r.ok ? 'good' : r.chip === 'Not confirmed' ? 'warn' : 'bad'}>{r.chip}</Chip>
							{/snippet}
						</Row>
					{/each}
				</Rows>
			{/if}
			{#if !running}
				<div><Button kind="primary" onclick={oncomplete}>Back to queue</Button></div>
			{/if}
		</Card>
	{/if}
</div>
