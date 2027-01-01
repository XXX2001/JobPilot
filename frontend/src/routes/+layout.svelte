<script lang="ts">
	import favicon from '$lib/assets/favicon.svg';
	import { ModeWatcher, toggleMode } from 'mode-watcher';
	import '../app.css';
	import { wsStatus, connectWs } from '$lib/stores/websocket';
	import { dailyLimit } from '$lib/stores/dailyLimit';
	import { toasts, dismissToast } from '$lib/stores/toast';
	import { onMount } from 'svelte';
	import StatusBar from '$lib/components/StatusBar.svelte';
	import LoginRequiredModal from '$lib/components/LoginRequiredModal.svelte';
	import HotkeyHelp from '$lib/components/HotkeyHelp.svelte';
	import { page } from '$app/stores';
	import { handle as hotkeyHandle, setCurrentRoute } from '$lib/utils/hotkeys';
	import { SCREENS, screenOf } from '$lib/utils/screens';
	import { Tabs } from '$lib/components/ui';
	import { Briefcase, Compass, FileText, House, LoaderCircle, Moon, Send, Settings, Sun, WifiOff, X } from 'lucide-svelte';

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
	const path = $derived($page.url.pathname);
	const screen = $derived(screenOf(path));
	const tab = $derived(screen?.tabs?.find(({ href }) => href === path));

	const dots: Record<string, string> = {
		success: 'bg-emerald-400',
		warning: 'bg-amber-400',
		error: 'bg-red-400'
	};
</script>

<svelte:head>
	<title>{[tab?.label ?? screen?.label, 'JobPilot'].filter(Boolean).join(' · ')}</title>
	<link rel="icon" href={favicon} />
</svelte:head>

<svelte:window onkeydown={hotkeyHandle} />

<ModeWatcher defaultMode="dark" />

<LoginRequiredModal />
<HotkeyHelp />

<!-- Global toast stack (top-right). Populated via pushToast() in $lib/stores/toast. -->
{#if $toasts.length > 0}
	<div class="fixed inset-x-4 top-4 z-[100] flex flex-col gap-2 md:left-auto md:w-[380px]">
		{#each $toasts as t (t.id)}
			<div role="status" class="flex items-start gap-3 rounded-[18px] bg-popover pl-[18px] pr-1 shadow-xl">
				{#if dots[t.kind]}
					<span class="mt-[21px] h-2 w-2 flex-none rounded-full {dots[t.kind]}"></span>
				{/if}
				<div class="min-w-0 flex-1 py-3">
					<p class="break-words text-sm font-medium">{t.message}</p>
					{#if t.href}
						<a
							href={t.href}
							class="-mb-2 inline-flex min-h-11 items-center text-sm font-semibold text-primary hover:underline"
							onclick={() => dismissToast(t.id)}
						>
							{t.hrefLabel ?? 'Open'}
						</a>
					{/if}
				</div>
				<button
					type="button"
					onclick={() => dismissToast(t.id)}
					class="grid h-12 w-11 flex-none place-items-center rounded-full text-muted-foreground hover:text-foreground"
					aria-label="Dismiss notification"
				>
					<X size={17} aria-hidden="true" />
				</button>
			</div>
		{/each}
	</div>
{/if}

<div class="flex h-dvh flex-col overflow-hidden text-foreground md:flex-row">
	<!-- Side bar; on a phone, a bar of tabs at the bottom -->
	<aside
		class="order-last flex flex-none border-t border-muted bg-background pb-[env(safe-area-inset-bottom)] md:order-none md:w-[232px] md:flex-col md:overflow-y-auto md:border-t-0 md:px-4 md:py-7"
	>
		<div class="hidden items-center gap-2.5 px-3 pb-6 md:flex">
			<span class="grid h-[26px] w-[26px] place-items-center rounded-[8px] bg-primary text-primary-foreground">
				<Compass size={16} strokeWidth={2.25} aria-hidden="true" />
			</span>
			<span class="text-xl font-bold leading-none tracking-tight">JobPilot</span>
		</div>

		<!-- The five screens -->
		<nav aria-label="Screens" class="flex min-w-0 flex-1 md:flex-none md:flex-col md:gap-1">
			{#each SCREENS as link (link.href)}
				{@const isActive = screen === link}
				{@const Icon = icons[link.href]}
				<a
					href={link.href}
					aria-current={isActive ? 'page' : undefined}
					class="flex h-[60px] min-w-0 flex-1 flex-col items-center justify-center gap-[3px] text-[12px] font-semibold transition-colors focus-visible:-outline-offset-2
						md:h-11 md:flex-none md:flex-row md:justify-start md:gap-3 md:rounded-[14px] md:px-3 md:text-[15.5px]
						{isActive
						? 'text-foreground md:bg-accent'
						: 'text-muted-foreground hover:text-foreground md:font-normal md:text-foreground/80 md:hover:bg-card'}"
				>
					<Icon aria-hidden="true" class="h-[22px] w-[22px] flex-none md:h-[18px] md:w-[18px] {isActive ? 'text-primary' : ''}" />
					{link.label}
				</a>
			{/each}
		</nav>

		<div class="hidden flex-1 md:block"></div>

		<!-- The connection, and the forms of the day. Today says that number itself. -->
		<div role="status" class="hidden min-h-9 items-center gap-3 px-3 text-xs text-muted-foreground md:flex">
			{#if $wsStatus === 'connected'}
				<span class="grid w-[18px] place-items-center"><span class="h-2 w-2 rounded-full bg-emerald-400"></span></span>
				<span>Live{#if $dailyLimit !== null && path !== '/'}<span class="tabular-nums">, {$dailyLimit.used} of {$dailyLimit.limit} places used today</span>{/if}</span>
			{:else if $wsStatus === 'reconnecting'}
				<LoaderCircle size={18} class="animate-spin text-amber-400" aria-hidden="true" />
				<span>Reconnecting…</span>
			{:else}
				<WifiOff size={18} class="text-red-400" aria-hidden="true" />
				<span>Offline</span>
			{/if}
		</div>

		<button
			type="button"
			onclick={toggleMode}
			class="hidden min-h-11 items-center gap-3 rounded-[14px] px-3 text-[15.5px] text-foreground/80 transition-colors hover:bg-card md:flex"
		>
			<Sun size={18} class="dark:hidden" aria-hidden="true" />
			<Moon size={18} class="hidden dark:block" aria-hidden="true" />
			<span class="dark:hidden">Light mode</span>
			<span class="hidden dark:block">Dark mode</span>
		</button>
	</aside>

	<div class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
		<!-- A bar that sticks to an edge undoes this padding (Jobs, Settings): change them together. -->
		<main class="relative flex-1 overflow-y-auto p-4 md:p-6">
			<div class="max-w-[1180px] pb-4 pt-1 md:pb-5 md:pr-3 md:pt-2">
				{#if screen?.tabs}
					<div class="mb-5 md:mb-6">
						<Tabs
							label={screen.label}
							current={path}
							items={screen.tabs.map(({ href, label }) => ({ id: href, href, label }))}
						/>
					</div>
				{/if}
				{@render children()}
			</div>
		</main>

		<StatusBar />
	</div>
</div>
