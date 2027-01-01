<script lang="ts">
	import { onMount, onDestroy, tick } from 'svelte';
	import { ApiError, apiFetch } from '$lib/api';
	import { messages, onWsConnect } from '$lib/stores/websocket';
	import { RefreshCw, X, Eye } from 'lucide-svelte';
	import { Button, Card, Empty, Fold, Loading, Menu, Notice, PageHead, Row, Rows } from '$lib/components/ui';
	import ApplyReviewModal, { type ApplyReview } from '$lib/components/ApplyReviewModal.svelte';
	import CVReviewPanel from '$lib/components/CVReviewPanel.svelte';
	import BatchPipelineTracker from '$lib/components/BatchPipelineTracker.svelte';
	import AutopilotBar from '$lib/components/AutopilotBar.svelte';
	import PrepareList from '$lib/components/PrepareList.svelte';
	import ShortlistRow, { type ApplyMode } from '$lib/components/ShortlistRow.svelte';
	import { errorText } from '$lib/utils/formModel';
	import { register, deregister } from '$lib/utils/hotkeys';
	import type { BindingHandle } from '$lib/utils/hotkeys';
	import { errorBody, linkProblem, needsLink, shortlist } from '$lib/utils/prepare';
	import type { Job, QueueMatch, SetupStatus } from '$lib/types/api';
	import type { AutopilotStatus, PrepareRequest, ShortlistLabel, ShortlistReport, SignedInSites } from '$lib/types/assist';

	type Phase = 'select' | 'review';

	let matches = $state<QueueMatch[]>([]);
	/** W02: automatic final submission is opt-in server-side (autopilot, or JOBPILOT_AUTO_SUBMIT_ENABLED). */
	let autoSubmitEnabled = $state(false);
	let modes = $state<Map<number, ApplyMode>>(new Map());
	let phase = $state<Phase>('select');
	let loading = $state(true);
	let error = $state('');
	let refreshing = $state(false);
	/** Where the paced board search stands: what is done, what waits and until when. */
	let planText = $state('');
	let refreshTimeout: ReturnType<typeof setTimeout> | null = null;

	type PreviewMatch = { title: string; company: string; score: number; location: string };
	let previewing = $state(false);
	let preview = $state<PreviewMatch[] | null>(null);
	let previewError = $state('');
	let confirmModal = $state<ApplyReview | null>(null);
	let reviewModal = $state<ReturnType<typeof ApplyReviewModal> | null>(null);

	// ── Prepare ────────────────────────────────────────────────────────────────
	let prepareList = $state<ReturnType<typeof PrepareList> | null>(null);
	let requests = $state<PrepareRequest[]>([]);
	let autopilot = $state<AutopilotStatus | null>(null);
	/** Whether a form model is chosen; null until the server has answered. */
	let formModel = $state<boolean | null>(null);
	let sites = $state<SignedInSites | null>(null);
	let report = $state<ShortlistReport | null>(null);
	let picked = $state<number[]>([]);
	let links = $state<Record<number, string>>({});
	/** Why the server refused a job. */
	let refusals = $state<Record<number, string>>({});
	/** Another link than the job's own: the server asked for it, or the owner wants it. */
	let otherLink = $state<Record<number, boolean>>({});
	/** The owner pressed Prepare: an empty or wrong link is named from then on. */
	let linksChecked = $state(false);
	let preparing = $state(false);
	let prepareError = $state('');
	let showHidden = $state(false);
	/** What just happened to a job, with the way back. */
	let notice = $state<{ text: string; error: string; undo: () => Promise<void> } | null>(null);
	let rowErrors = $state<Record<number, string>>({});
	/** The jobs with a Skip or a label on its way. */
	let changing = $state<number[]>([]);
	/** Counts the owner's changes: a list read before one of them is read again. */
	let changes = 0;
	let loadError = $state('');

	const taken = $derived(new Set(requests.map((request) => request.job_id)));
	const list = $derived(shortlist(matches, { skipsMayHide: report?.skips_may_hide ?? false, taken }));
	const total = $derived(list.apply.length + list.maybe.length + list.skip.length);
	const visible = $derived([
		...list.apply,
		...list.maybe,
		...list.skip,
		...(showHidden ? list.hidden : [])
	]);
	const chosen = $derived(visible.filter((match) => picked.includes(match.id)));
	const refused = $derived(chosen.filter((match) => refusals[match.id]));
	/** Review & Apply takes the ticked jobs, or every job when none is ticked. */
	const activeMatches = $derived(
		chosen.length ? chosen : [...list.apply, ...list.maybe, ...list.skip]
	);

	/** The keyboard-focused card. */
	let focusedId = $state<number | null>(null);
	let hotkeyHandle: BindingHandle | null = null;

	function defaultMode(job: Job): ApplyMode {
		const easy = job.apply_method === 'easy_apply' || job.apply_method === 'auto';
		return easy && autoSubmitEnabled ? 'auto' : 'manual';
	}

	$effect(() => {
		const lastMsg = $messages[$messages.length - 1];
		if (lastMsg?.type === 'status' && (lastMsg.progress >= 1.0 || lastMsg.progress < 0)) {
			refreshing = false;
			if (refreshTimeout) {
				clearTimeout(refreshTimeout);
				refreshTimeout = null;
			}
			if (lastMsg.progress >= 1.0) loadQueue();
		}
		// A board search or a description just finished: show where the plan stands now.
		if (lastMsg?.type === 'status') syncPlanText();
	});

	async function syncPlanText() {
		try {
			const status = await apiFetch<{ plan?: { text: string } | null }>('/api/queue/status');
			planText = status.plan?.text ?? '';
		} catch {
			// Keep the last text: the status route may be unavailable for a moment
		}
	}

	async function loadQueue(): Promise<void> {
		const before = changes;
		try {
			autoSubmitEnabled = (await apiFetch<SetupStatus>('/api/settings/status')).auto_submit_enabled;
		} catch {
			autoSubmitEnabled = false; // fail closed: never offer Auto on an unknown capability
		}
		try {
			const data = await apiFetch<{ matches: QueueMatch[]; total: number }>('/api/queue');
			if (before !== changes || changing.length) return await afterChange();
			matches = data.matches ?? [];
			loadError = '';
			const m = new Map<number, ApplyMode>(modes);
			for (const match of matches) {
				if (!m.has(match.id)) m.set(match.id, defaultMode(match.job));
			}
			modes = m;
			picked = picked.filter((id) => matches.some((match) => match.id === id));
		} catch (e) {
			loadError = errorText(e);
		} finally {
			loading = false;
		}
	}

	/** The owner changed a job while the list was read: read it again when that is done. */
	async function afterChange(): Promise<void> {
		while (changing.length) await new Promise((resolve) => setTimeout(resolve, 200));
		return loadQueue();
	}

	/** Skipped jobs stay in the list until this report allows hiding them. */
	async function loadReport() {
		try {
			report = await apiFetch<ShortlistReport>('/api/shortlist/report');
		} catch {
			report = null; // unknown: hide nothing
		}
	}

	async function loadSites() {
		try {
			sites = await apiFetch<SignedInSites>('/api/browser/signed-in-sites');
		} catch {
			sites = null; // the server says which link is missing
		}
	}

	/** Check backend batch status and sync local refreshing state. */
	async function syncBatchStatus() {
		try {
			const status = await apiFetch<{
				running: boolean;
				last_status: any;
				plan?: { text: string } | null;
			}>('/api/queue/status');
			planText = status.plan?.text ?? '';
			if (status.running) {
				refreshing = true;
				if (refreshTimeout) clearTimeout(refreshTimeout);
				refreshTimeout = setTimeout(() => { refreshing = false; }, 5 * 60 * 1000);
			} else {
				refreshing = false;
				if (refreshTimeout) { clearTimeout(refreshTimeout); refreshTimeout = null; }
			}
		} catch {
			// Ignore — status endpoint may not be available
		}
	}

	async function refreshQueue() {
		if (refreshing) return; // Prevent double-click
		refreshing = true;
		if (refreshTimeout) clearTimeout(refreshTimeout);
		refreshTimeout = setTimeout(() => {
			refreshing = false;
		}, 5 * 60 * 1000);
		try {
			const started = await apiFetch<{ plan?: { text: string } | null }>('/api/queue/refresh', {
				method: 'POST'
			});
			planText = started.plan?.text ?? planText;
		} catch (e) {
			// 409 = already running — keep refreshing state
			if (e instanceof ApiError && e.status === 409) return;
			error = errorText(e);
			refreshing = false;
			if (refreshTimeout) {
				clearTimeout(refreshTimeout);
				refreshTimeout = null;
			}
		}
	}

	/** Dry-run: preview what today's batch WOULD match without committing rows. */
	async function previewMatches() {
		if (previewing || refreshing) return;
		previewing = true;
		previewError = '';
		try {
			const data = await apiFetch<{
				status: string;
				matches: PreviewMatch[];
				total: number;
			}>('/api/queue/refresh?dry_run=true', { method: 'POST' });
			preview = data.matches ?? [];
		} catch (e) {
			// 409 = a batch is already running — can't preview right now.
			if (e instanceof ApiError && e.status === 409) {
				previewError = 'A search is already running — try the preview again once it finishes.';
			} else {
				previewError = errorText(e);
			}
		} finally {
			previewing = false;
		}
	}

	function dismissPreview() {
		preview = null;
		previewError = '';
	}

	/** Every match of this job: two searches can find the same one, and it is shown once. */
	const twins = (match: QueueMatch) => matches.filter((other) => other.job_id === match.job_id);

	/** Change a job on the server. A failure is shown at the job; true when it worked. */
	async function change(match: QueueMatch, act: () => Promise<void>): Promise<boolean> {
		if (changing.includes(match.job_id)) return false;
		changing = [...changing, match.job_id];
		delete rowErrors[match.id];
		try {
			await act();
			return true;
		} catch (e) {
			rowErrors[match.id] = errorText(e);
			return false;
		} finally {
			// A list that was read before this change is out of date.
			changes++;
			changing = changing.filter((id) => id !== match.job_id);
		}
	}

	/** Skip takes the job off the queue at once, so that it survives a reload. */
	async function setMode(match: QueueMatch, mode: ApplyMode) {
		if (mode !== 'skip') {
			modes = new Map(modes).set(match.id, mode);
			return;
		}
		const next = visible[visible.indexOf(match) + 1] ?? visible[visible.indexOf(match) - 1];
		const same = twins(match);
		const done = await change(match, async () => {
			for (const { id } of same) await apiFetch(`/api/queue/${id}/skip`, { method: 'PATCH' });
		});
		if (!done) return;
		matches = matches.filter((other) => other.job_id !== match.job_id);
		if (focusedId === match.id) focusedId = next?.id ?? null;
		pick(match, false);
		notice = {
			text: `Skipped “${match.job.title}”.`,
			error: '',
			undo: async () => {
				for (const { id } of same) {
					await apiFetch(`/api/queue/${id}/status`, {
						method: 'PATCH',
						body: JSON.stringify({ status: 'new' })
					});
				}
				changes++;
				matches = [...matches.filter((other) => other.job_id !== match.job_id), ...same];
			}
		};
	}

	async function putLabels(rows: { id: number; label: ShortlistLabel }[]) {
		for (const { id, label } of rows) {
			await apiFetch(`/api/shortlist/${id}/label`, {
				method: 'PUT',
				body: JSON.stringify({ label })
			});
			changes++;
			matches = matches.map((other) => (other.id === id ? { ...other, owner_label: label } : other));
		}
		await loadReport();
	}

	/** The owner corrects, or confirms, what the shortlist thinks of a job. */
	async function setLabel(match: QueueMatch, label: ShortlistLabel) {
		const before = twins(match).map((row) => ({
			id: row.id,
			label: (row.owner_label ?? null) as ShortlistLabel
		}));
		if (!(await change(match, () => putLabels(before.map(({ id }) => ({ id, label })))))) return;
		if (label === 'reject') pick(match, false);
		const moved = label === 'want' && match.triage === 'skip';
		if (label !== 'reject' && !moved) return;
		notice = {
			text: moved
				? `“${match.job.title}” is now under Worth a look.`
				: `“${match.job.title}” is off the list.`,
			error: '',
			undo: () => putLabels(before)
		};
	}

	/** Gone at once, so that a second click does nothing; back when it did not work. */
	async function undoLast() {
		const last = notice;
		if (!last) return;
		notice = null;
		try {
			await last.undo();
		} catch (e) {
			notice ??= { ...last, error: errorText(e) };
		}
	}

	function pick(match: QueueMatch, on: boolean) {
		picked = on ? [...new Set([...picked, match.id])] : picked.filter((id) => id !== match.id);
		delete refusals[match.id];
		if (!on) delete otherLink[match.id];
		prepareError = '';
	}

	/** Its own link leads to a site that JobPilot does not open. */
	const lacksLink = (match: QueueMatch) => needsLink(match.job.apply_url || match.job.url, sites);
	const asksLink = (match: QueueMatch) =>
		formModel !== false && (otherLink[match.id] || lacksLink(match));
	const problemOf = (match: QueueMatch) =>
		linksChecked && asksLink(match) ? linkProblem(links[match.id] ?? '', sites) : '';

	/** Queue the ticked jobs: all of them or none. A refusal is shown at the jobs it names. */
	async function prepare(jobs = chosen) {
		if (preparing || !jobs.length || formModel === false) return;
		linksChecked = true;
		prepareError = '';
		const unlinked = jobs.filter((match) => problemOf(match));
		if (unlinked.length) {
			prepareError =
				unlinked.length === 1
					? `“${unlinked[0].job.title}” needs the employer's link.`
					: `${unlinked.length} jobs need the employer's link.`;
			await show(unlinked[0].id);
			return;
		}
		const given = jobs.filter((match) => asksLink(match));
		refusals = {};
		preparing = true;
		try {
			await apiFetch('/api/prepare', {
				method: 'POST',
				body: JSON.stringify({
					match_ids: jobs.map((match) => match.id),
					links: Object.fromEntries(given.map((match) => [match.id, links[match.id].trim()]))
				})
			});
			for (const { id } of jobs) {
				delete otherLink[id];
				delete links[id];
			}
			picked = [];
			linksChecked = false;
			focusedId = null;
			await prepareList?.load();
			await tick();
			document.querySelector('main')?.scrollTo({ top: 0 });
		} catch (e) {
			const { match_ids, needs_link } = errorBody(e);
			if (match_ids?.length) {
				for (const id of match_ids) {
					refusals[id] = errorText(e);
					if (needs_link) otherLink[id] = true;
				}
				prepareError =
					match_ids.length === 1
						? 'Nothing was prepared yet: one job needs a look.'
						: `Nothing was prepared yet: ${match_ids.length} jobs need a look.`;
				// The link it had was refused: the next press must bring another one.
				linksChecked = false;
				await show(match_ids[0]);
			} else {
				prepareError = errorText(e);
				if (e instanceof ApiError && e.status === 404) await loadQueue();
			}
		} finally {
			preparing = false;
		}
	}

	async function show(id: number) {
		await tick();
		document.getElementById(`job-${id}`)?.scrollIntoView({ block: 'center' });
		document.querySelector<HTMLInputElement>(`[data-link="${id}"]`)?.focus();
	}

	function leaveOut() {
		const rest = chosen.filter((match) => !refusals[match.id]);
		picked = rest.map((match) => match.id);
		prepare(rest);
	}

	/** A long group shows its first rows; the rest on a press, or when the keyboard reaches them. */
	const FIRST = 8;
	let expanded = $state<Record<string, boolean>>({});
	const cut = (title: string, group: QueueMatch[]) =>
		expanded[title]
			? group
			: group.filter(
					(match, at) =>
						at < FIRST ||
						match.id === focusedId ||
						picked.includes(match.id) ||
						!!refusals[match.id] ||
						!!rowErrors[match.id]
				);
	const groups = $derived([
		['Apply first', list.apply],
		['Worth a look', list.maybe],
		['Probably not', list.skip]
	] as const);
	/** Why a job is among the hidden ones. */
	const goneText = (match: QueueMatch) =>
		match.triage === 'closed' ? 'closed' : match.owner_label === 'reject' ? 'refused' : 'skipped';
	/** The search plan in one sentence; the rest is folded. */
	const planShort = $derived(`${planText.split(/;|\.(?=\s|$)/)[0]}.`);

	function proceedToReview() {
		phase = 'review';
	}

	function backToSelect() {
		phase = 'select';
	}

	function onRunComplete() {
		phase = 'select';
		loadQueue();
	}

	// Selection shortcuts work only while the cards are on screen.
	const selectionActive = $derived(
		phase === 'select' && confirmModal === null && !refreshing && !loading
	);

	/** Move keyboard focus to another visible card, round the ends. */
	async function moveFocus(step: 1 | -1) {
		if (!selectionActive || visible.length === 0) return;
		const at = visible.findIndex((match) => match.id === focusedId);
		const next = at < 0 ? (step > 0 ? 0 : visible.length - 1) : at + step;
		focusedId = visible[(next + visible.length) % visible.length].id;
		for (const [title, group] of groups) {
			if (group.findIndex((match) => match.id === focusedId) >= FIRST) expanded[title] = true;
		}
		await tick();
		document.getElementById(`job-${focusedId}`)?.scrollIntoView({ block: 'nearest' });
	}

	/** Act on the focused card. A closed posting cannot be picked or changed. */
	function onFocused(act: (match: QueueMatch) => void) {
		if (!selectionActive) return;
		const match = visible.find((other) => other.id === focusedId);
		if (match && match.triage !== 'closed') act(match);
	}

	let unsubWsConnect: (() => void) | null = null;

	onMount(() => {
		loadQueue();
		loadReport();
		loadSites();
		syncBatchStatus();
		// On WS reconnect (e.g. after page refresh), re-sync batch status
		unsubWsConnect = onWsConnect(syncBatchStatus);

		// Both queue components register on '/queue'.
		// Guard actions by phase and let confirmation own Escape.
		hotkeyHandle = register('/queue', {
			j:      { label: 'Move focus down',      action: () => moveFocus(1) },
			k:      { label: 'Move focus up',        action: () => moveFocus(-1) },
			x:      { label: 'Tick focused card',    action: () => onFocused((match) => pick(match, !picked.includes(match.id))) },
			p:      { label: 'Prepare the ticked jobs', action: () => { if (selectionActive) prepare(); } },
			a:      { label: 'Set focused card to Auto',   action: () => { if (autoSubmitEnabled) onFocused((match) => setMode(match, 'auto')); } },
			m:      { label: 'Set focused card to Manual', action: () => onFocused((match) => setMode(match, 'manual')) },
			s:      { label: 'Set focused card to Skip',   action: () => onFocused((match) => setMode(match, 'skip')) },
			Enter:  { label: 'Review & apply',        action: () => { if (selectionActive && activeMatches.length > 0) proceedToReview(); } },
			Escape: { label: 'Close modal / clear focus', action: () => {
				// Confirm-apply modal takes precedence when open.
				if (confirmModal) { reviewModal?.decide('cancel'); return; }
				if (phase === 'select') focusedId = null;
			} }
		}, { group: 'Jobs' });
	});

	onDestroy(() => {
		unsubWsConnect?.();
		if (refreshTimeout) clearTimeout(refreshTimeout);
		if (hotkeyHandle) deregister(hotkeyHandle);
	});
</script>

{#snippet rows(group: QueueMatch[], hidden = false)}
	<Rows>
		{#each group as match (match.id)}
			<ShortlistRow
				{match}
				gone={hidden ? goneText(match) : ''}
				picked={picked.includes(match.id)}
				focused={match.id === focusedId}
				mode={modes.get(match.id) ?? 'manual'}
				{autoSubmitEnabled}
				asksLink={asksLink(match)}
				bind:link={() => links[match.id] ?? '', (value) => (links[match.id] = value)}
				linkProblem={problemOf(match)}
				ownLink={!lacksLink(match)}
				onlink={formModel === false
					? undefined
					: async (other) => {
							otherLink[match.id] = other;
							if (other) await show(match.id);
						}}
				refusal={refusals[match.id] ?? ''}
				error={rowErrors[match.id] ?? ''}
				busy={changing.includes(match.job_id)}
				onpick={(on) => pick(match, on)}
				onmode={(mode) => setMode(match, mode)}
				onlabel={(label) => setLabel(match, label)}
			/>
		{/each}
	</Rows>
{/snippet}

{#snippet top()}
	{#if formModel === false}
		<Notice>
			The form model is off, so JobPilot cannot prepare forms.
			<a href="/settings?tab=form-model" class="font-semibold text-primary hover:underline">Choose one in Settings</a>.
			Review & Apply still works.
		</Notice>
	{/if}
	<AutopilotBar bind:status={autopilot} />
	{#if planText}
		<div data-testid="search-plan" class="flex flex-wrap items-center gap-x-3 text-sm text-muted-foreground">
			<p class="break-words">{planShort}</p>
			{#if planText.replace(/\.$/, '') !== planShort.slice(0, -1)}
				<Fold><p class="max-w-[72ch] break-words">{planText}</p></Fold>
			{/if}
		</div>
	{/if}
{/snippet}

<div class="page">
	<PageHead
		title="Jobs"
		sub={total ? `${total} ${total === 1 ? 'job' : 'jobs'} to look at` : undefined}
	>
		{#if phase === 'select' && !refreshing && !loading && activeMatches.length > 0}
			<Button
				kind={formModel === false ? 'primary' : 'plain'}
				onclick={proceedToReview}
				title="Read the tailored CV of each job, then start them one by one"
			>
				Review & Apply ({activeMatches.length})
			</Button>
		{/if}
		<Button icon={RefreshCw} busy={refreshing} onclick={refreshQueue}>
			{refreshing ? 'Scanning…' : 'Scan for Jobs'}
		</Button>
		<Menu>
			<button
				type="button"
				class="menuitem"
				onclick={previewMatches}
				disabled={previewing || refreshing}
				title="Preview today's matches without saving anything"
			>
				<Eye size={16} aria-hidden="true" />
				{previewing ? 'Previewing…' : "Preview today's matches"}
			</button>
		</Menu>
	</PageHead>

	{#if error}
		<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>
	{/if}
	{#if previewError}
		<Notice kind="warn" onclose={() => (previewError = '')}>{previewError}</Notice>
	{/if}
	{#if previewing}<Loading label="Previewing" rows={2} />{/if}

	{#if preview !== null}
		<Card
			title="Preview"
			sub="{preview.length} match{preview.length === 1 ? '' : 'es'}, nothing saved"
		>
			{#snippet actions()}<Button icon={X} aria-label="Dismiss preview" onclick={dismissPreview} />{/snippet}
			{#if preview && preview.length === 0}
				<p class="text-sm">No jobs would match today's settings.</p>
			{:else}
				<Rows>
					{#each preview ?? [] as item, idx (idx)}
						<Row
							title={item.title}
							sub="{item.company}{item.location ? ` · ${item.location}` : ''}"
							side="{Math.round(item.score)}%"
						/>
					{/each}
				</Rows>
			{/if}
		</Card>
	{/if}

	{#if phase === 'review'}
		<div><CVReviewPanel matches={activeMatches} {modes} hotkeysBlocked={confirmModal !== null} onback={backToSelect} oncomplete={onRunComplete} /></div>
	{:else}
		<PrepareList
			bind:this={prepareList}
			bind:requests
			bind:enabled={formModel}
			{sites}
			{autopilot}
			onreleased={loadQueue}
			{top}
		>
			{#if refreshing}
				<BatchPipelineTracker />
			{:else if loading}
				<Card><Loading label="Loading jobs" rows={6} /></Card>
			{:else if loadError && !matches.length}
				<Notice kind="bad">
					<div class="flex flex-wrap items-center gap-3">
						<p class="min-w-0 flex-1 break-words">The jobs could not be read. {loadError}</p>
						<Button
							kind="quiet"
							onclick={() => {
								loading = true;
								loadQueue();
							}}
						>
							Try again
						</Button>
					</div>
				</Notice>
			{:else if total === 0 && list.hidden.length === 0 && requests.length === 0}
				<Card>
					<Empty title="No job to look at." text="A search finds new ones.">
						<Button icon={RefreshCw} busy={refreshing} onclick={refreshQueue}>Scan for Jobs</Button>
					</Empty>
				</Card>
			{:else}
				{#if loadError}
					<Notice kind="warn">The list may be out of date. {loadError}</Notice>
				{/if}
				{#if notice}
					<div role="presentation" class="sticky -top-4 z-10 bg-background py-1 md:-top-6">
						<Notice onclose={() => (notice = null)}>
							<div class="flex flex-wrap items-center gap-x-3">
								<p class="min-w-0 flex-1 break-words">
									{notice.text}
									{#if notice.error}<span class="text-red-600 dark:text-red-400">{notice.error}</span>{/if}
								</p>
								<Button kind="quiet" onclick={undoLast}>Undo</Button>
							</div>
						</Notice>
					</div>
				{/if}

				{@const firstGroup = groups.find(([, group]) => group.length)?.[0]}
				{#each groups as [title, group] (title)}
					{#if group.length}
						<Card
							{title}
							sub="{group.length} {group.length === 1 ? 'job' : 'jobs'}{title === firstGroup && formModel
								? '. Tick jobs to prepare their forms.'
								: ''}"
						>
							{#snippet actions()}
								{#if title === 'Apply first' && group.length > 1 && formModel}
									{@const all = group.every((match) => picked.includes(match.id))}
									<Button kind="quiet" onclick={() => group.forEach((match) => pick(match, !all))}>
										{all ? 'Untick all' : 'Tick all'}
									</Button>
								{/if}
							{/snippet}
							{#if title === 'Probably not' && report && group.some((match) => match.triage === 'skip')}
								<p class="max-w-[72ch] text-sm text-muted-foreground">
									{#if report.wanted_but_skipped}
										JobPilot skipped {report.wanted_but_skipped} job{report.wanted_but_skipped === 1
											? ''
											: 's'} you want, so what it skips stays in view.
									{:else}
										JobPilot hides these once you have marked 15 good matches and it skipped none of
										them ({report.wanted_labelled} so far).
									{/if}
								</p>
							{/if}
							{@render rows(cut(title, group))}
							{#if group.length > FIRST}
								<div>
									<Button
										kind="quiet"
										aria-expanded={!!expanded[title]}
										onclick={() => (expanded[title] = !expanded[title])}
									>
										{expanded[title] ? 'Show fewer' : 'Show all'}
									</Button>
								</div>
							{/if}
						</Card>
					{/if}
				{/each}

				{#if list.hidden.length}
					<section aria-label="Hidden jobs" class="min-w-0 rounded-card bg-card px-[18px] py-2.5 md:px-6">
						<Button kind="quiet" aria-expanded={showHidden} onclick={() => (showHidden = !showHidden)} class="whitespace-normal text-left">
							{showHidden ? 'Hide' : 'Show'} {report?.skips_may_hide
								? 'skipped, closed and refused jobs'
								: 'closed and refused jobs'} ({list.hidden.length})
						</Button>
						{#if showHidden}<div class="px-2.5 pb-2 pt-2">{@render rows(list.hidden, true)}</div>{/if}
					</section>
				{/if}

				{#if chosen.length && formModel !== false}
					<div class="sticky -bottom-4 z-10 -mx-4 bg-background px-4 py-3 md:-bottom-6 md:-mx-6 md:px-6">
						<div class="flex flex-wrap items-center gap-x-3 gap-y-2">
							<p role="status" class="min-w-0 flex-1 break-words text-sm {prepareError ? 'text-amber-600 dark:text-amber-400' : 'text-muted-foreground'}">
								{prepareError || `${chosen.length} ticked`}
							</p>
							{#if refused.length && refused.length < chosen.length}
								<Button onclick={leaveOut} disabled={preparing}>
									Prepare the other {chosen.length - refused.length}
								</Button>
							{/if}
							<Button kind="primary" onclick={() => prepare()} disabled={preparing}>
								{preparing ? 'Preparing…' : `Prepare (${chosen.length})`}
							</Button>
						</div>
					</div>
				{/if}
			{/if}
		</PrepareList>
	{/if}
</div>

<ApplyReviewModal bind:this={reviewModal} bind:review={confirmModal} />
