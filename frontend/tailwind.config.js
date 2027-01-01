import tailwindcssAnimate from "tailwindcss-animate";

/** Every shade of a Tailwind colour is the one tone of app.css, which changes with the mode. */
const tone = (name) =>
	Object.fromEntries(
		[200, 300, 400, 500, 600, 700].map((shade) => [shade, `hsl(var(--${name}) / <alpha-value>)`])
	);

/** One font everywhere, without a request to another server. */
const font = ["Inter", "system-ui", "-apple-system", "Segoe UI", "sans-serif"];

/** @type {import('tailwindcss').Config} */
const config = {
	darkMode: ["class"],
	content: ["./src/**/*.{html,js,svelte,ts}"],
	safelist: ["dark"],
	theme: {
		container: {
			center: true,
			padding: "2rem",
			screens: {
				"2xl": "1400px"
			}
		},
		extend: {
			colors: {
				border: "hsl(var(--border) / <alpha-value>)",
				input: "hsl(var(--input) / <alpha-value>)",
				green: tone("good"),
				emerald: tone("good"),
				yellow: tone("warn"),
				amber: tone("warn"),
				orange: tone("warn"),
				red: tone("bad"),
				blue: tone("info"),
				sky: tone("info"),
				purple: tone("other"),
				ring: "hsl(var(--ring) / <alpha-value>)",
				background: "hsl(var(--background) / <alpha-value>)",
				foreground: "hsl(var(--foreground) / <alpha-value>)",
				primary: {
					DEFAULT: "hsl(var(--primary) / <alpha-value>)",
					foreground: "hsl(var(--primary-foreground) / <alpha-value>)"
				},
				secondary: {
					DEFAULT: "hsl(var(--secondary) / <alpha-value>)",
					foreground: "hsl(var(--secondary-foreground) / <alpha-value>)"
				},
				destructive: {
					DEFAULT: "hsl(var(--destructive) / <alpha-value>)",
					foreground: "hsl(var(--destructive-foreground) / <alpha-value>)"
				},
				muted: {
					DEFAULT: "hsl(var(--muted) / <alpha-value>)",
					foreground: "hsl(var(--muted-foreground) / <alpha-value>)"
				},
				accent: {
					DEFAULT: "hsl(var(--accent) / <alpha-value>)",
					foreground: "hsl(var(--accent-foreground) / <alpha-value>)"
				},
				popover: {
					DEFAULT: "hsl(var(--popover) / <alpha-value>)",
					foreground: "hsl(var(--popover-foreground) / <alpha-value>)"
				},
				card: {
					DEFAULT: "hsl(var(--card) / <alpha-value>)",
					foreground: "hsl(var(--card-foreground) / <alpha-value>)"
				},
			},
			borderRadius: {
				"2xl": "calc(var(--radius) + 8px)",
				xl: "calc(var(--radius) + 4px)",
				lg: "var(--radius)",
				md: "calc(var(--radius) - 2px)",
				sm: "calc(var(--radius) - 4px)",
				DEFAULT: "0.5rem"
			},
			fontFamily: { sans: font, mono: font },
			// text-xs is in app.css, with the other measures of the shared parts.
			fontSize: {
				sm: ["0.9375rem", "1.4rem"],
			},
			// Flat cards; what floats above the page keeps its shadow.
			boxShadow: { sm: "none", DEFAULT: "none", md: "none", inner: "none" },
			keyframes: {
				"accordion-down": {
					from: { height: "0" },
					to: { height: "var(--bits-accordion-content-height)" },
				},
				"accordion-up": {
					from: { height: "var(--bits-accordion-content-height)" },
					to: { height: "0" },
				},
				"caret-blink": {
					"0%,70%,100%": { opacity: "1" },
					"20%,50%": { opacity: "0" },
				},
				"fade-out-down": {
					"0%": { opacity: "1", transform: "translateY(0) scale(1)" },
					"100%": { opacity: "0", transform: "translateY(16px) scale(0.98)" },
				},
			},
			animation: {
				"accordion-down": "accordion-down 0.2s ease-out",
				"accordion-up": "accordion-up 0.2s ease-out",
				"caret-blink": "caret-blink 1.25s ease-out infinite",
				"fade-out-down": "fade-out-down 0.3s ease-in forwards",
			},
		},
	},
	plugins: [tailwindcssAnimate],
};

export default config;
