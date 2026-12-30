// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import react from '@astrojs/react';
import sitemap from '@astrojs/sitemap';
import tailwindcss from '@tailwindcss/vite';
import { copyFile } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import starlightLinksValidator from 'starlight-links-validator';
import { sidebar } from './src/sidebar.mjs';

// Public site for CLIO, served by GitHub Pages at clio.iowarp.ai.
// The home page (/) is a standalone Astro page (src/pages/index.astro) with
// its own light layout; guides and examples are Starlight pages under /docs/. Older tutorial URLs redirect there; drafts appear only in `pnpm dev`.

/** @type {string[]} */
const SITEMAP_EXCLUDED_PATHS = [];

export default defineConfig({
	site: 'https://clio.iowarp.ai',
	trailingSlash: 'ignore',
	// Fetch a page as soon as a link to it is hovered or tapped, so moving
	// between the home page and the docs feels immediate.
	prefetch: { prefetchAll: true, defaultStrategy: 'hover' },
	redirects: {
		'/docs.html': '/docs/',
		'/uninstall.html': '/docs/install/',
		'/contributing.html': '/docs/contributing/',
		'/tutorials': '/docs/examples/',
		'/tutorials/guides/first-analysis': '/docs/data-sources/ndp/',
		'/tutorials/guides/install-a-blueprint': '/docs/plugins-and-connectors/',
		'/tutorials/guides/local-model': '/docs/connect-a-model/',
		'/tutorials/guides/add-an-mcp-server': '/docs/plugins-and-connectors/',
		'/tutorials/guides/docker-on-a-server': '/docs/server-setup/',
		'/tutorials/guides/remote-deployment': '/docs/compute/overview/',
		'/docs/blueprints': '/docs/plugins-and-connectors/',
		'/versions': '/docs/',
		'/docs/versions': '/docs/',
		// Phase 2 consolidation redirects
		'/docs/web-search': '/docs/literature-and-web-search/',
		'/docs/literature': '/docs/literature-and-web-search/',
		'/docs/long-term-memory': '/docs/memory/',
		'/docs/evidence': '/docs/memory/',
		'/docs/memory-and-evidence': '/docs/memory/',
		'/docs/branch-and-rewind': '/docs/sessions/',
		'/docs/exports': '/docs/sessions/',
		'/docs/questions': '/docs/commands/',
		'/docs/tasks/session-coordination': '/docs/subagents/',
		'/docs/files': '/docs/working-with-files/',
		'/docs/files/attach': '/docs/working-with-files/',
		'/docs/files/references': '/docs/working-with-files/',
		'/docs/files/download-or-link': '/docs/working-with-files/',
		'/docs/files/connect': '/docs/working-with-files/',
		'/docs/files/manage': '/docs/working-with-files/',
		'/docs/files/knowledge': '/docs/knowledge-bases/',
		'/docs/files/ndp': '/docs/data-sources/ndp/',
		'/docs/files/ndp-streams': '/docs/data-sources/ndp/',
		'/docs/examples/ndp-earthscope': '/docs/data-sources/ndp/',
		'/docs/examples/ndp-science': '/docs/data-sources/ndp/',
		'/docs/examples/ground-motion': '/docs/data-sources/ndp/',
		'/docs/models-and-usage': '/docs/connect-a-model/',
		'/docs/install-with-ai': '/docs/install/',
		'/docs/uninstall': '/docs/install/',
		'/docs/live-sources': '/docs/dashboards/',
		'/docs/ask-clio': '/docs/workspace-panels/',
		'/docs/capture': '/docs/plugins-and-connectors/',
		'/docs/privacy': '/docs/security-and-sandbox/',
		'/docs/examples/reports-and-slides': '/docs/working-with-files/',
		'/docs/examples/check-a-dataset': '/docs/working-with-files/',
		'/docs/examples/research-notes': '/docs/knowledge-bases/',
		'/docs/tasks': '/docs/subagents/',
		'/docs/tasks/subagents': '/docs/subagents/',
		'/docs/tasks/recorded-conversations': '/docs/subagents/',
		'/docs/tasks/activity': '/docs/automations-and-long-runs/',
		'/docs/tasks/goals': '/docs/automations-and-long-runs/',
		'/docs/tasks/workflows': '/docs/flows/',
		'/docs/tasks/scripts': '/docs/automations-and-long-runs/',
		'/docs/best-of-n': '/docs/flows/',
		'/docs/long-running-work': '/docs/automations-and-long-runs/',
		'/docs/background-work-reference': '/docs/automations-and-long-runs/',
		'/docs/scripts': '/docs/automations-and-long-runs/',
		'/docs/browser': '/docs/notebooks-and-browser/',
		'/docs/sdk/plugins': '/docs/plugins/package/',
		'/docs/sdk/build-a-plugin': '/docs/plugins/write-a-file/',
		'/docs/agents-and-plugins': '/docs/plugins-and-connectors/',
		'/docs/connectors': '/docs/plugins-and-connectors/',
		'/docs/extensions': '/docs/plugins-and-connectors/',
		'/docs/mcp-servers': '/docs/plugins-and-connectors/',
		'/docs/apps': '/docs/interactive-apps/',
		'/docs/desktop-control': '/docs/interactive-apps/',
		'/docs/marketplaces': '/docs/extensions-catalog/',
		'/docs/marketplaces/manage': '/docs/extensions-catalog/',
		'/docs/hooks': '/docs/hooks-and-injections/',
		'/docs/injections': '/docs/hooks-and-injections/',
		'/docs/permissions': '/docs/security-and-sandbox/',
		'/docs/compute': '/docs/compute/overview/',
		'/docs/relay': '/docs/compute/overview/',
		'/docs/relay/install': '/docs/compute/overview/',
		'/docs/relay/connect': '/docs/compute/overview/',
		'/docs/relay/files': '/docs/compute/overview/',
		'/docs/relay/services': '/docs/compute/overview/',
		'/docs/relay/studies': '/docs/compute/overview/',
		'/docs/relay/ssh-slurm': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/worker': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/iri': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/tapis': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/globus': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/skypilot': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/local': '/docs/compute/hpc-and-cloud/',
		'/docs/relay/secure-and-open': '/docs/compute/approvals-and-limits/',
		'/docs/relay/approvals': '/docs/compute/approvals-and-limits/',
		'/docs/relay/spending': '/docs/compute/approvals-and-limits/',
		'/docs/relay/network': '/docs/compute/approvals-and-limits/',
		'/docs/relay/cli': '/docs/compute/approvals-and-limits/',
		'/docs/relay/troubleshooting': '/docs/compute/approvals-and-limits/',
	},
	integrations: [
		starlight({
			title: 'CLIO',
			description:
				'An open-source AI workspace for scientific data: data discovery, analysis, expert agents, and provenance in one place.',
			logo: { src: './src/assets/brand/clio-mark-small.svg', alt: 'CLIO' },
			favicon: '/clio-mark-small.svg',
			social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/iowarp/clio-agent' }],
			editLink: { baseUrl: 'https://github.com/iowarp/clio-agent/edit/develop/site/' },
			lastUpdated: true,
			customCss: ['./src/styles/global.css'],
			// Wrap long prompts and commands instead of scrolling sideways; copy still copies the exact text.
			expressiveCode: { defaultProps: { wrap: true } },
			components: {
				Header: './src/components/starlight/Header.astro',
				Footer: './src/components/starlight/Footer.astro',
				ThemeProvider: './src/components/starlight/ThemeProvider.astro',
				ThemeSelect: './src/components/starlight/ThemeSelect.astro',
			},
			plugins: [starlightLinksValidator({
				errorOnLocalLinks: false,
				// Static native HTML endpoints are checked by the archive browser tests;
				// the home page is a custom page the validator cannot read.
				exclude: ['/conversations/**', '/', '/#download'],
			})],
			sidebar,
		}),
		// Registering the sitemap here replaces Starlight's default one, so
		// redirect-only alias pages can be left out of it.
		sitemap({ filter: (page) => !SITEMAP_EXCLUDED_PATHS.some((path) => page.endsWith(path)) }),
		// GitHub Pages cannot redirect /sitemap.xml, so publish the index there too.
		{
			name: 'clio-sitemap-alias',
			hooks: {
				'astro:build:done': async ({ dir }) => {
					await copyFile(new URL('sitemap-index.xml', dir), new URL('sitemap.xml', dir));
				},
			},
		},
		// Every docs page as Markdown at /docs/<path>.md, and llms.txt listing them: the
		// text the guide plugin bundles, with site links, for outside agents to read.
		{
			name: 'clio-docs-markdown',
			hooks: {
				'astro:build:done': async ({ dir }) => {
					execFileSync(process.execPath, ['scripts/export-docs-markdown.mjs', '--target', 'site', '--out', fileURLToPath(dir)], { stdio: 'inherit' });
				},
			},
		},
		react(),
	],
	vite: {
		plugins: [tailwindcss()],
		// Keep Satteri's native loader beside its platform package during
		// prerendering; bundling it changes createRequire(import.meta.url).
		ssr: { external: ['satteri'] },
	},
});
