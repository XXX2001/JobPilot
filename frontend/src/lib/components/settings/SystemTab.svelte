<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Card, Chip, Loading, Row, Rows } from '$lib/components/ui';
	import type { SetupStatus } from '$lib/types/api';

	let setupStatus = $state<SetupStatus | null>(null);
	let systemLoading = $state(true);

	async function loadSystem() {
		systemLoading = true;
		try {
			setupStatus = await apiFetch<SetupStatus>('/api/settings/status');
		} catch {
			//
		} finally {
			systemLoading = false;
		}
	}

	onMount(() => {
		loadSystem();
	});
</script>

{#if systemLoading}
	<Card title="System Status"><Loading rows={3} /></Card>
{:else if setupStatus}
	<Card title="System Status" sub={setupStatus.setup_complete ? 'All systems operational' : 'Setup incomplete'}>
		<Rows>
			{#each [
				{ label: 'Writing model', ok: setupStatus.llm_key_set, hint: 'Claude Code or Codex CLI on PATH (LLM_PROVIDER=auto), or LLM_API_KEY / LLM_BASE_URL in .env; used for CV tailoring and written answers' },
				{ label: 'Tectonic Engine', ok: setupStatus.tectonic_found, hint: 'Local LaTeX compiler (download via script or cargo install)' },
				{ label: 'Base CV Uploaded', ok: setupStatus.base_cv_uploaded, hint: 'Master .tex file uploaded under Documents' }
			] as part (part.label)}
				<Row title={part.label} sub={part.hint}>
					{#snippet side()}<Chip tone={part.ok ? 'good' : 'warn'}>{part.ok ? 'Ready' : 'Missing'}</Chip>{/snippet}
				</Row>
			{/each}
		</Rows>
	</Card>
{/if}
