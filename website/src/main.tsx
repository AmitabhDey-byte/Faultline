import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Hero } from './Hero';
import { Brand, Icon } from './icons';
import { capabilities, coffee, installOptions, npmPackage, releases, repository } from './product';
import workspaceImage from './assets/faultline-workspace.webp';
import '@fontsource-variable/geist/wght.css';
import '@fontsource-variable/jetbrains-mono/wght.css';
import './styles.css';

const navItems = [
  { id: 'product', label: 'Product' },
  { id: 'install', label: 'Install' },
  { id: 'roadmap', label: 'Roadmap' },
  { id: 'support', label: 'Support' },
];

function Header() {
  const [theme, setTheme] = useState(document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');
  const [menuOpen, setMenuOpen] = useState(false);
  const [active, setActive] = useState('');
  const menuButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'dark' ? '#09090b' : '#f5f6ef');
    try {
      localStorage.setItem('faultline-theme', theme);
    } catch {
      // The current theme still works when storage is unavailable.
    }
  }, [theme]);

  useEffect(() => {
    const sections = navItems.map(({ id }) => document.getElementById(id)).filter((section) => section !== null);
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        setActive((previous) => entry.isIntersecting ? entry.target.id : previous === entry.target.id ? '' : previous);
      }
    }, { rootMargin: '-17% 0px -62%' });
    sections.forEach((section) => observer.observe(section));
    return () => observer.disconnect();
  }, []);

  return (
    <header className="site-header" onKeyDown={(event) => {
      if (event.key === 'Escape' && menuOpen) {
        setMenuOpen(false);
        menuButton.current?.focus();
      }
    }}>
      <div className="header-inner page-width">
        <Brand />
        <nav id="main-navigation" className={`site-nav${menuOpen ? ' open' : ''}`} aria-label="Main navigation">
          {navItems.map(({ id, label }) => (
            <a key={id} href={`#${id}`} aria-current={active === id ? 'location' : undefined}
              onClick={(event) => {
                if (menuOpen) {
                  event.preventDefault();
                  document.getElementById(id)?.querySelector('h2')?.focus({ preventScroll: true });
                  window.location.hash = id;
                  setMenuOpen(false);
                }
              }}>{label}</a>
          ))}
        </nav>
        <div className="header-actions">
          <button className="icon-button theme-button" type="button"
            aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            title={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={19} />
          </button>
          <a href={repository} target="_blank" rel="noreferrer" className="icon-button header-github" aria-label="Faultline on GitHub" title="Faultline on GitHub">
            <Icon name="github" size={19} />
          </a>
          <a className="button primary header-install" href="#install"><Icon name="terminal" size={16} /> Install</a>
          <button className="icon-button menu-toggle" ref={menuButton} type="button"
            aria-expanded={menuOpen} aria-controls="main-navigation" aria-label={menuOpen ? 'Close menu' : 'Open menu'}
            onClick={() => setMenuOpen(!menuOpen)}>
            <Icon name={menuOpen ? 'close' : 'menu'} />
          </button>
        </div>
      </div>
    </header>
  );
}

function Cursor() {
  const ring = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const pointer = window.matchMedia('(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)');
    const node = ring.current;
    if (!node) return;
    let frame = 0;
    let position = { x: 0, y: 0 };
    let target = { x: 0, y: 0 };
    let visible = false;

    function update() {
      frame = 0;
      if (!node) return;
      position = { x: position.x + (target.x - position.x) * 0.34, y: position.y + (target.y - position.y) * 0.34 };
      node.style.transform = `translate3d(${position.x}px,${position.y}px,0)`;
      if (Math.hypot(target.x - position.x, target.y - position.y) > 0.35) {
        frame = window.requestAnimationFrame(update);
      }
    }

    function move(event: PointerEvent) {
      if (!node || !pointer.matches || event.pointerType !== 'mouse') return;
      target = { x: event.clientX, y: event.clientY };
      if (!visible) position = target;
      visible = true;
      node.dataset.visible = 'true';
      node.dataset.active = String(event.target instanceof Element && Boolean(event.target.closest('a, button, summary')));
      if (!frame) frame = window.requestAnimationFrame(update);
    }

    function hide() {
      visible = false;
      if (node) node.dataset.visible = 'false';
    }

    function click(event: PointerEvent) {
      if (!node || event.pointerType !== 'mouse' || !pointer.matches) return;
      node.querySelector('.cursor-ripple')?.animate(
        [{ scale: '0.55', opacity: 0.6 }, { scale: '2.2', opacity: 0 }],
        { duration: 365, easing: 'cubic-bezier(.18,.7,.3,1)' },
      );
    }

    window.addEventListener('pointermove', move, { passive: true });
    window.addEventListener('pointerdown', click, { passive: true });
    window.addEventListener('blur', hide);
    document.documentElement.addEventListener('pointerleave', hide);
    pointer.addEventListener('change', hide);
    return () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerdown', click);
      window.removeEventListener('blur', hide);
      document.documentElement.removeEventListener('pointerleave', hide);
      pointer.removeEventListener('change', hide);
      window.cancelAnimationFrame(frame);
    };
  }, []);

  return <div className="custom-cursor" ref={ring} aria-hidden="true"><span /><i className="cursor-ripple" /></div>;
}

function Product() {
  return (
    <section className="section page-width" id="product" aria-labelledby="product-heading">
      <div className="section-intro">
        <p className="eyebrow">Inside Faultline</p>
        <h2 id="product-heading" tabIndex={-1}>Your terminal knows what failed. <em>Faultline knows why.</em></h2>
      </div>
      <div className="product-grid">
        <figure className="workspace">
          <div className="workspace-bar"><span><Icon name="terminal" size={16} /> Faultline workspace</span><span>Terminal UI</span></div>
          <img src={workspaceImage} alt="Faultline terminal workspace showing the pixel owl, diagnosis editor, and API, help, and support shortcuts" width={1385} height={831} loading="lazy" />
          <figcaption>Run <code>faultline</code> to open the interactive workspace.</figcaption>
        </figure>
        <div className="capabilities">
          {capabilities.map((feature) => (
            <article key={feature.title}>
              <span className="feature-icon"><Icon name={feature.icon} /></span>
              <div>
                <h3>{feature.title}</h3>
                <p>{feature.body}</p>
                <code><span>$</span> {feature.snippet}</code>
              </div>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}

function Privacy() {
  return (
    <section className="privacy section" id="privacy" aria-labelledby="privacy-heading">
      <div className="page-width privacy-grid">
        <div className="section-intro">
          <p className="eyebrow"><Icon name="shield" size={17} /> Privacy &amp; security</p>
          <h2 id="privacy-heading" tabIndex={-1}>You control what goes online.</h2>
          <p>Run Faultline offline with built-in rules or a local model. For cloud diagnosis, review a redacted preview before approving a request. Error history stays on your machine, and applying a reviewed fix requires your approval.</p>
          <a className="text-link" href={`${repository}#privacy-and-security`} target="_blank" rel="noreferrer">Read the privacy documentation</a>
        </div>
        <dl className="provider-list" aria-label="Supported integrations">
          <div><dt>Offline rules</dt><dd>Built in, no account required</dd></div>
          <div><dt>Local models</dt><dd>Ollama and compatible loopback servers</dd></div>
          <div><dt>Cloud inference</dt><dd>Faultline Hosted, Gemini, OpenAI, Grok, OpenRouter, and compatible endpoints</dd></div>
          <div><dt>Shell integrations</dt><dd>Automatic prompts in Bash and Zsh. Manual shortcuts in Fish and PowerShell.</dd></div>
        </dl>
      </div>
    </section>
  );
}

function Install() {
  const [selected, setSelected] = useState(0);
  const [feedback, setFeedback] = useState('');
  const timeout = useRef(0);
  const option = installOptions[selected];

  useEffect(() => () => window.clearTimeout(timeout.current), []);

  function select(index: number) {
    window.clearTimeout(timeout.current);
    setFeedback('');
    setSelected(index);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(option.command);
      setFeedback('Copied!');
    } catch {
      setFeedback('Select and copy the command.');
    }
    window.clearTimeout(timeout.current);
    timeout.current = window.setTimeout(() => setFeedback(''), 2600);
  }

  return (
    <section className="section page-width install-section" id="install" aria-labelledby="install-heading">
      <div className="section-intro">
        <p className="eyebrow">Installation</p>
        <h2 id="install-heading" tabIndex={-1}>Get Faultline.</h2>
        <p>Install Faultline for your platform, then run it from your terminal.</p>
        <div className="install-links">
          <a className="text-link" href={npmPackage} target="_blank" rel="noreferrer">npm package</a>
          <a className="text-link" href={releases} target="_blank" rel="noreferrer">GitHub releases</a>
        </div>
      </div>
      <div className="install-panel">
        <div className="install-tabs" role="tablist" aria-label="Installation platforms">
          {installOptions.map(({ id, label }, index) => (
            <button key={id} id={`tab-${id}`} type="button" role="tab"
              aria-selected={selected === index} aria-controls={`panel-${id}`} tabIndex={selected === index ? 0 : -1}
              onClick={() => select(index)}
              onKeyDown={(event) => {
                const keys: Record<string, number> = {
                  ArrowRight: (index + 1) % installOptions.length,
                  ArrowLeft: (index + installOptions.length - 1) % installOptions.length,
                  Home: 0,
                  End: installOptions.length - 1,
                };
                const next = keys[event.key];
                if (next === undefined) return;
                event.preventDefault();
                select(next);
                document.getElementById(`tab-${installOptions[next].id}`)?.focus();
              }}>{label}</button>
          ))}
        </div>
        {installOptions.map(({ id }, index) => (
          <div key={id} id={`panel-${id}`} role="tabpanel" aria-labelledby={`tab-${id}`} hidden={index !== selected}>
            {index === selected && (
              <>
                <div className="install-toolbar">
                  <span><Icon name="terminal" size={16} /> {option.shell}</span>
                  <button type="button" className="copy-button" onClick={copy}>
                    <Icon name={feedback === 'Copied!' ? 'check' : 'copy'} size={16} /> {feedback === 'Copied!' ? feedback : 'Copy'}
                  </button>
                </div>
                <pre tabIndex={0}><code>{option.command}</code></pre>
                <div className="install-note"><strong>{option.summary}</strong><p>{option.detail}</p></div>
              </>
            )}
          </div>
        ))}
        <p className="copy-feedback" role="status">{feedback}</p>
      </div>
    </section>
  );
}

function Roadmap() {
  return (
    <section className="section roadmap" id="roadmap" aria-labelledby="roadmap-heading">
      <div className="page-width roadmap-grid">
        <div className="section-intro">
          <p className="eyebrow">Roadmap</p>
          <h2 id="roadmap-heading" tabIndex={-1}>What’s ahead.</h2>
          <p>Track releases and help shape Faultline with a reproducible error or a feature request.</p>
          <a className="text-link" href={`${repository}/issues`} target="_blank" rel="noreferrer">Browse GitHub issues</a>
        </div>
        <div className="roadmap-list">
          <div><span>Available</span><p>Read-only Git context, Bash and Zsh pipeline diagnosis, local Error Memory, and fix verification for supported Python dependency errors.</p></div>
          <div><span>On the roadmap</span><p>Broader offline coverage for common Linux errors and evaluation of optional PTY capture.</p></div>
        </div>
      </div>
    </section>
  );
}

function Support() {
  return (
    <section className="section page-width support" id="support" aria-labelledby="support-heading">
      <div className="support-panel">
        <div className="section-intro">
          <p className="eyebrow"><Icon name="coffee" size={17} /> Support Faultline</p>
          <h2 id="support-heading" tabIndex={-1}>Help build a smarter terminal.</h2>
          <p>Faultline is an independent developer project. If it has made debugging easier for you, consider supporting its continued development.</p>
        </div>
        <a className="button coffee-button" href={coffee} target="_blank" rel="noreferrer"><Icon name="coffee" size={19} /> Buy Me a Coffee</a>
      </div>
    </section>
  );
}

function Footer() {
  return (
    <footer className="site-footer">
      <div className="page-width footer-inner">
        <div><Brand /><p>Less debugging. More building.</p></div>
        <nav aria-label="Footer">
          <a href={repository} target="_blank" rel="noreferrer">GitHub</a>
          <a href={`${repository}#readme`} target="_blank" rel="noreferrer">Documentation</a>
          <a href={coffee} target="_blank" rel="noreferrer">Support the project</a>
        </nav>
      </div>
    </footer>
  );
}

function App() {
  return (
    <>
      <a className="skip-link" href="#product">Skip to product details</a>
      <div id="top" />
      <Header />
      <main>
        <Hero />
        <Product />
        <Privacy />
        <Install />
        <Roadmap />
        <Support />
      </main>
      <Footer />
      <Cursor />
    </>
  );
}

const root = document.getElementById('root');
if (root) createRoot(root).render(<App />);
