<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLAttributes } from 'svelte/elements';

	interface Props extends Omit<HTMLAttributes<HTMLUListElement>, 'class' | 'children'> {
		children: Snippet;
	}
	let { children, ...rest }: Props = $props();
</script>

<!-- The words of a row line up with the heading of the card; the ground of a row is 10 px wider. -->
<ul class="-mx-2.5 flex min-w-0 flex-col gap-0.5" {...rest}>{@render children()}</ul>
