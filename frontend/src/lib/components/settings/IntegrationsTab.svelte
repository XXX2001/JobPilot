<script lang="ts">
	import GmailConnectCard from '$lib/components/GmailConnectCard.svelte';
	import MailboxTrackingCard from '$lib/components/MailboxTrackingCard.svelte';
</script>

<div class="page">
	<header class="px-1">
		<h2 class="text-[17px] font-semibold">Integrations</h2>
		<p class="text-sm text-muted-foreground">Accounts JobPilot may read.</p>
	</header>
	<GmailConnectCard />
	<MailboxTrackingCard />
</div>
