<script lang="ts">
	import favicon from '$lib/assets/favicon.svg';
	import { ModeWatcher, toggleMode } from 'mode-watcher';
	import '../app.css';
	import { wsStatus, connectWs } from '$lib/stores/websocket';
	import { dailyLimit, limitColour } from '$lib/stores/dailyLimit';
	import { toasts, dismissToast } from '$lib/stores/toast';
	import { onMount } from 'svelte';
	import StatusBar from '$lib/components/StatusBar.svelte';
	import LoginRequiredModal from '$lib/components/LoginRequiredModal.svelte';
	import HotkeyHelp from '$lib/components/HotkeyHelp.svelte';
	import { page } from '$app/stores';
	import { handle as hotkeyHandle, setCurrentRoute } from '$lib/utils/hotkeys';
	import { SCREENS, screenOf } from '$lib/utils/screens';
	import { Briefcase, Compass, FileText, House, Loader2, Moon, Send, Settings, Sun, WifiOff } from 'lucide-svelte';

	let { children } = $props();

	onMount(() => {
		connectWs();
	});

	// Keep the dispatcher in sync with the current route.
	$effect(() => {
		setCurrentRoute($page.route.id ?? '/');
	});

	const icons: Record<string, typeof House> = {
		'/': House,
		'/queue': Briefcase,
		'/tracker': Send,
		'/cv': FileText,
		'/settings': Settings
	};
	const screen = $derived(screenOf($page.url.pathname));
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
</svelte:head>

<svelte:window onkeydown={hotkeyHandle} />

<ModeWatcher defaultMode="dark" />

<LoginRequiredModal />
<HotkeyHelp />

<!-- Global toast stack (top-right). Populated via pushToast() in $lib/stores/toast. -->
{#if $toasts.length > 0}
	<div class="fixed top-4 right-4 z-[100] flex flex-col gap-2 max-w-sm">
		{#each $toasts as t (t.id)}
			<div
				role="status"
				class="rounded-lg border px-4 py-3 shadow-lg bg-card/95
					{t.kind === 'success'
						? 'border-emerald-500/30'
						: t.kind === 'warning'
							? 'border-amber-500/30'
							: t.kind === 'error'
								? 'border-red-500/30'
								: 'border-border'}"
			>
				<div class="flex items-start gap-3">
					<div class="flex-1 min-w-0">
						<p class="text-sm font-medium leading-snug text-foreground break-words">{t.message}</p>
						{#if t.href}
							<a
								href={t.href}
								class="mt-1 inline-block text-xs text-primary hover:underline"
								onclick={() => dismissToast(t.id)}
							>
								{t.hrefLabel ?? 'Open'}
							</a>
						{/if}
					</div>
					<button
						onclick={() => dismissToast(t.id)}
						class="text-muted-foreground hover:text-foreground text-xs flex-shrink-0 mt-0.5 transition-colors"
						aria-label="Dismiss notification"
					>
						✕
					</button>
				</div>
			</div>
		{/each}
	</div>
{/if}

<div class="flex h-dvh flex-col text-foreground overflow-hidden md:flex-row">
	<!-- Sidebar; on a phone, a bar at the bottom -->
	<aside class="order-last flex flex-shrink-0 border-t bg-background px-1 py-1 md:order-none md:w-[224px] md:flex-col md:gap-1 md:border-t-0 md:px-4 md:py-6">
		<!-- Wordmark -->
		<div class="mb-5 hidden items-center gap-2.5 px-3 md:flex">
			<span class="grid h-7 w-7 place-items-center rounded-[9px] bg-primary text-primary-foreground">
				<Compass size={16} strokeWidth={2.25} />
			</span>
			<span class="text-xl font-bold leading-none tracking-tight">JobPilot</span>
		</div>

		<!-- The five screens -->
		<nav aria-label="Screens" class="flex flex-1 md:flex-none md:flex-col md:gap-1">
			{#each SCREENS as link (link.href)}
				{@const isActive = screen === link}
				{@const Icon = icons[link.href]}
				<a
					href={link.href}
					aria-current={isActive ? 'page' : undefined}
					class="flex min-h-11 flex-1 flex-col items-center justify-center gap-0.5 rounded-md text-[11px] transition-colors md:flex-none md:flex-row md:justify-start md:gap-3 md:px-3 md:text-sm
						{isActive
						? 'font-semibold text-foreground md:bg-accent'
						: 'text-muted-foreground hover:text-foreground md:hover:bg-card'}"
				>
					<Icon size={18} class={isActive ? 'text-primary' : ''} />
					{link.label}
				</a>
			{/each}
		</nav>

		<!-- Spacer -->
		<div class="hidden flex-1 md:block"></div>

		<!-- WS status indicator -->
		<div class="px-3 py-2 hidden items-center gap-2.5 text-xs text-muted-foreground md:flex">
			{#if $wsStatus === 'connected'}
				<span class="h-2 w-2 rounded-full bg-emerald-400"></span>
				<span>Live</span>
			{:else if $wsStatus === 'reconnecting'}
				<Loader2 size={14} class="animate-spin text-amber-400" />
				<span>Reconnecting…</span>
			{:else}
				<WifiOff size={14} class="text-red-400" />
				<span>Offline</span>
			{/if}
		</div>

		<!-- Daily limit pill -->
		{#if $dailyLimit !== null}
			<div class="px-3 py-1 hidden items-center gap-2 text-xs md:flex">
				<span class="font-medium {limitColour($dailyLimit.used)}">
					{$dailyLimit.used} / {$dailyLimit.limit} today
				</span>
			</div>
		{/if}

		<!-- Dark mode toggle -->
		<button
			onclick={toggleMode}
			class="hidden items-center gap-3 px-3 py-2 md:flex rounded-md text-sm text-muted-foreground
				hover:text-foreground hover:bg-card transition-colors"
		>
			<Sun size={16} class="dark:hidden" />
			<Moon size={16} class="hidden dark:block" />
			<span class="dark:hidden">Light mode</span>
			<span class="hidden dark:block">Dark mode</span>
		</button>
	</aside>

	<!-- Main area -->
	<div class="flex min-h-0 min-w-0 flex-col flex-1 overflow-hidden">
		<!-- Page content -->
		<main class="flex-1 overflow-y-auto p-4 md:p-6">
			{#if screen?.tabs}
				<nav aria-label={screen.label} class="mb-6 flex w-fit gap-1 rounded-xl bg-card p-1">
					{#each screen.tabs as tab (tab.href)}
						{@const isOpen = $page.url.pathname === tab.href}
						<a
							href={tab.href}
							aria-current={isOpen ? 'page' : undefined}
							class="rounded-lg px-4 py-2 text-sm transition-colors {isOpen
								? 'bg-accent font-semibold text-foreground'
								: 'text-muted-foreground hover:text-foreground'}"
						>
							{tab.label}
						</a>
					{/each}
				</nav>
			{/if}
			{@render children()}
		</main>

		<!-- Status bar -->
		<StatusBar />
	</div>
</div>
