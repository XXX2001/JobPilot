<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { RefreshCw } from 'lucide-svelte';
	import { Button, Card, Empty, Fold, Loading, Notice, PageHead, Row, Rows } from '$lib/components/ui';
	import { shortDate } from '$lib/utils/dates';
	import { fileName, loadJobNames, type JobName } from '$lib/utils/documentJobs';
	import { errorText } from '$lib/utils/formModel';
	import type { Document, LetterRegenerateResponse } from '$lib/types/api';

	let documents = $state<Document[]>([]);
	let names = $state<Map<number, JobName>>(new Map());
	let preview = $state<HTMLDivElement>();
	let docsLoading = $state(true);
	let error = $state('');
	let successMsg = $state('');
	let currentLetterPath = $state('');
	let profileLoading = $state(true);
	/** Not read is not the same as none. */
	let profileFailed = $state(false);
	let docsFailed = $state(false);

	// Currently previewed match + cache-busting timestamp for the iframe.
	let selectedMatchId = $state<number | null>(null);
	let ts = $state(Date.now());
	let regeneratingId = $state<number | null>(null);

	async function loadProfile() {
		profileLoading = true;
		profileFailed = false;
		try {
			const p = await apiFetch<{ base_letter_path?: string }>('/api/settings/profile');
			currentLetterPath = p.base_letter_path ?? '';
		} catch {
			profileFailed = true;
		} finally {
			profileLoading = false;
		}
	}

	async function loadDocs() {
		docsLoading = true;
		docsFailed = false;
		try {
			const docs = await apiFetch<Document[]>('/api/documents');
			const letters = docs.filter((d) => d.doc_type === 'letter');
			names = await loadJobNames(letters.map((d) => d.job_match_id));
			documents = letters;
			if (selectedMatchId === null && documents.length > 0) {
				selectedMatchId = documents[0].job_match_id ?? null;
			}
		} catch {
			docsFailed = true;
		} finally {
			docsLoading = false;
		}
	}

	function selectMatch(matchId: number | null | undefined) {
		if (matchId == null) return;
		selectedMatchId = matchId;
		ts = Date.now();
		// On a phone the preview is under the list.
		preview?.scrollIntoView?.({ block: 'nearest' });
	}

	async function regenerate(matchId: number | null | undefined) {
		if (matchId == null) return;
		regeneratingId = matchId;
		error = '';
		successMsg = '';
		try {
			const result = await apiFetch<LetterRegenerateResponse>(
				`/api/documents/${matchId}/letter/regenerate`,
				{ method: 'POST' }
			);
			successMsg = `New letter written for ${titleOf(result.match_id)}.`;
			selectedMatchId = matchId;
			// Bump the timestamp to force the iframe to reload the fresh PDF.
			ts = Date.now();
		} catch (e) {
			error = errorText(e);
		} finally {
			regeneratingId = null;
		}
	}

	const titleOf = (matchId: number | null | undefined) =>
		(matchId != null ? names.get(matchId)?.title : undefined) ?? 'Job no longer listed';

	onMount(() => {
		loadProfile();
		loadDocs();
	});
</script>

{#snippet unread(text: string, again: () => void)}
	<div role="alert" class="flex flex-wrap items-center gap-x-3 gap-y-1">
		<p class="text-base">{text}</p>
		<Button kind="quiet" onclick={again}>Try again</Button>
	</div>
{/snippet}

<div class="page">
	<PageHead
		title="Letters"
		sub={!docsLoading && documents.length > 0
			? `${documents.length} ${documents.length === 1 ? 'letter' : 'letters'}`
			: undefined}
	/>

	{#if error}
		<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>
	{/if}
	{#if successMsg}
		<Notice kind="good" onclose={() => (successMsg = '')}>{successMsg}</Notice>
	{/if}

	<Card title="Base letter">
		{#if profileLoading}
			<Loading label="Loading the base letter" rows={1} />
		{:else if profileFailed}
			{@render unread('The base letter could not be read.', loadProfile)}
		{:else if currentLetterPath}
			<div class="min-w-0">
				<p class="text-base [overflow-wrap:anywhere]">{fileName(currentLetterPath)}</p>
				<Fold>{currentLetterPath}</Fold>
			</div>
		{:else}
			<p class="text-base">No base letter template configured.</p>
		{/if}
	</Card>

	<div
		class={documents.length > 0
			? 'grid items-start gap-5 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]'
			: 'flex flex-col'}
	>
		<Card title="Tailored letters">
			{#if docsLoading}
				<Loading rows={4} />
			{:else if docsFailed}
				{@render unread('The letters could not be read.', loadDocs)}
			{:else if documents.length === 0}
				<Empty
					title="No letter yet."
					text="Write the first one with “Write cover letter” on a job’s page."
				/>
			{:else}
				<Rows>
					{#each documents as doc (doc.id)}
						<Row
							title={titleOf(doc.job_match_id)}
							sub={doc.job_match_id != null ? names.get(doc.job_match_id)?.employer : undefined}
							side={shortDate(doc.created_at)}
							current={doc.job_match_id != null && doc.job_match_id === selectedMatchId}
							onclick={() => selectMatch(doc.job_match_id)}
						>
							{#snippet actions()}
								<Button
									icon={RefreshCw}
									busy={doc.job_match_id != null && regeneratingId === doc.job_match_id}
									onclick={() => regenerate(doc.job_match_id)}
									title="Regenerate letter"
									aria-label="Regenerate letter"
								/>
							{/snippet}
						</Row>
					{/each}
				</Rows>
			{/if}
		</Card>

		{#if documents.length > 0}
			<div bind:this={preview} class="min-w-0 lg:sticky lg:top-0">
				<Card title="Preview" sub={selectedMatchId != null ? titleOf(selectedMatchId) : undefined}>
					{#if selectedMatchId != null}
						<iframe
							src={`/api/documents/${selectedMatchId}/letter/pdf?t=${ts}`}
							class="w-full rounded-[14px] border-0 bg-muted"
							style="height: calc(100dvh - 190px); min-height: 480px"
							title="Cover letter PDF preview"
						></iframe>
					{:else}
						<p class="text-base">Pick a letter to read it.</p>
					{/if}
				</Card>
			</div>
		{/if}
	</div>
</div>
