<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Upload, Eye, GitCompare } from 'lucide-svelte';
	import { Button, Card, Empty, Fold, Loading, Notice, PageHead, Row, Rows } from '$lib/components/ui';
	import { shortDate } from '$lib/utils/dates';
	import { fileName, loadJobNames, type JobName } from '$lib/utils/documentJobs';
	import { errorText } from '$lib/utils/formModel';
	import type { Document } from '$lib/types/api';

	let documents = $state<Document[]>([]);
	let docsLoading = $state(true);
	let names = $state<Map<number, JobName>>(new Map());
	let uploading = $state(false);
	let error = $state('');
	let successMsg = $state('');
	let dragOver = $state(false);
	let currentCvPath = $state('');
	let profileLoading = $state(true);
	/** Not read is not the same as none. */
	let profileFailed = $state(false);
	let docsFailed = $state(false);

	async function loadProfile() {
		profileLoading = true;
		profileFailed = false;
		try {
			const p = await apiFetch<{ base_cv_path?: string }>('/api/settings/profile');
			currentCvPath = p.base_cv_path ?? '';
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
			const cvs = docs.filter((d) => d.doc_type === 'cv');
			names = await loadJobNames(cvs.map((d) => d.job_match_id));
			documents = cvs;
		} catch {
			docsFailed = true;
		} finally {
			docsLoading = false;
		}
	}

	async function handleFileUpload(file: File) {
		uploading = true;
		error = '';
		successMsg = '';

		try {
			const fd = new FormData();
			fd.append('file', file, file.name);

			const result = await apiFetch<{ path: string; filename: string; size_bytes: number }>(
				'/api/settings/profile/cv-upload',
				{ method: 'POST', body: fd }
			);

			currentCvPath = result.path;
			profileFailed = false;
			successMsg = 'CV saved.';
		} catch (e) {
			error = errorText(e);
		} finally {
			uploading = false;
		}
	}

	function onDragOver(e: DragEvent) {
		e.preventDefault();
		dragOver = true;
	}

	function onDragLeave() {
		dragOver = false;
	}

	function onDrop(e: DragEvent) {
		e.preventDefault();
		dragOver = false;
		const file = e.dataTransfer?.files[0];
		if (file) handleFileUpload(file);
	}

	function onFileInput(e: Event) {
		const file = (e.target as HTMLInputElement).files?.[0];
		if (file) handleFileUpload(file);
	}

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
		title="CV"
		sub={!docsLoading && documents.length > 0
			? `${documents.length} tailored ${documents.length === 1 ? 'version' : 'versions'}`
			: undefined}
	/>

	{#if error}
		<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>
	{/if}
	{#if successMsg}
		<Notice kind="good" onclose={() => (successMsg = '')}>{successMsg}</Notice>
	{/if}

	<Card title="Base CV">
		<div class="grid gap-3 md:grid-cols-2 md:items-center md:gap-5">
			<div class="min-w-0">
				{#if profileFailed}
					{@render unread('The CV could not be read.', loadProfile)}
				{:else if !profileLoading && currentCvPath}
					<p class="text-base [overflow-wrap:anywhere]">{fileName(currentCvPath)}</p>
					<Fold>{currentCvPath}</Fold>
				{:else if !profileLoading}
					<p class="text-base">No base CV yet.</p>
				{/if}
			</div>
			<div
				class="relative flex min-h-14 items-center justify-center gap-2.5 rounded-pill px-5 py-3 text-center text-sm font-semibold transition-colors focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-ring {dragOver
					? 'bg-primary/15'
					: 'bg-press hover:bg-muted'}"
				ondragover={onDragOver}
				ondragleave={onDragLeave}
				ondrop={onDrop}
				role="region"
				aria-label="Drop zone for .tex file"
			>
				<input
					type="file"
					accept=".tex,.cls"
					onchange={onFileInput}
					class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
					aria-label="Upload .tex or .cls CV template"
				/>
				<Upload size={17} class="pointer-events-none flex-none" aria-hidden="true" />
				<span class="pointer-events-none">
					{#if uploading}
						Uploading…
					{:else}
						<span class="hidden md:inline">Drop a .tex file here, or choose one</span>
						<span class="md:hidden">Choose a .tex file</span>
					{/if}
				</span>
			</div>
		</div>
	</Card>

	<Card title="Tailored CVs">
		{#if docsLoading}
			<Loading rows={5} />
		{:else if docsFailed}
			{@render unread('The tailored CVs could not be read.', loadDocs)}
		{:else if documents.length === 0}
			<Empty title="No tailored CV yet." text="One is made when a search matches a job." />
		{:else}
			<Rows>
				{#each documents as doc (doc.id)}
					{@const job = doc.job_match_id != null ? names.get(doc.job_match_id) : undefined}
					<Row title={job?.title ?? 'Job no longer listed'}>
						<!-- On a phone the date goes under the title, which needs the width. -->
						{#snippet sub()}
							{job?.employer}<span class="md:hidden">{job?.employer ? ' · ' : ''}{shortDate(doc.created_at)}</span>
						{/snippet}
						{#snippet side()}
							<span class="hidden md:inline">{shortDate(doc.created_at)}</span>
						{/snippet}
						{#snippet actions()}
							{#if doc.pdf_path}
								<Button
									icon={Eye}
									href="/api/documents/{doc.job_match_id}/cv/pdf"
									target="_blank"
									rel="noopener noreferrer"
									title="View PDF"
									aria-label="View PDF"
								/>
							{/if}
							{#if doc.diff_json}
								<Button
									icon={GitCompare}
									href="/jobs/{doc.job_match_id}?tab=diff"
									title="View diff"
									aria-label="View diff"
								/>
							{/if}
						{/snippet}
					</Row>
				{/each}
			</Rows>
		{/if}
	</Card>
</div>
