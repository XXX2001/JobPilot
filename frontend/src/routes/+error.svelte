<script lang="ts">
	import { page } from '$app/state';
	import { Button, PageHead } from '$lib/components/ui';

	const gone = $derived(page.status === 404);
</script>

<div class="page">
	<PageHead title={gone ? 'Page not found' : 'This page could not open'} sub="Error {page.status}" />
	<p class="text-base">
		{gone ? 'Nothing is at this address.' : 'Something went wrong. Reload the page, or go back to Today.'}
	</p>
	<div><Button kind="primary" href="/">Back to Today</Button></div>
</div>
