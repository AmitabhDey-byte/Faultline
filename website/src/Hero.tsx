import { useEffect, useRef, useState } from 'react';
import { Icon } from './icons';
import { repository } from './product';
import terrain from './assets/fault-terrain.webp';

type Scene = 'failure' | 'diagnosis';

const motionPreference = '(prefers-reduced-motion: reduce)';

function Terminal({ scene, openDiagnosis }: { scene: Scene; openDiagnosis: () => void }) {
  const [step, setStep] = useState(0);
  const [run, setRun] = useState(0);

  useEffect(() => {
    if (scene === 'failure') return;
    if (window.matchMedia(motionPreference).matches) {
      setStep(3);
      return;
    }

    setStep(0);
    const timers = [470, 1080, 1900].map((delay, index) => (
      window.setTimeout(() => setStep(index + 1), delay)
    ));
    return () => timers.forEach(window.clearTimeout);
  }, [scene, run]);

  const diagnosed = scene === 'diagnosis';
  const status = ['Reading stderr', 'Matching signatures', 'Root cause found', 'Diagnosis complete'][step];

  return (
    <figure className="terminal" aria-label="Simulated Faultline terminal">
      <div className="terminal-bar">
        <div className="window-dots" aria-hidden="true"><i /><i /><i /></div>
        <span className="terminal-file"><Icon name="terminal" size={15} /> {diagnosed ? 'faultline / analysis' : 'workspace / train.py'}</span>
        <button className="replay-control" type="button" title={diagnosed ? 'Replay demonstration' : 'Run simulated diagnosis'}
          onClick={() => diagnosed ? setRun(run + 1) : openDiagnosis()}>
          <Icon name={diagnosed ? 'replay' : 'diagnostic'} size={15} />
          <span>{diagnosed ? 'Replay' : 'Diagnose'}</span>
        </button>
      </div>
      {diagnosed ? (
        <div className="terminal-body analysis" key={run}>
          <div className="command">
            <span className="prompt">$</span>
            <span className="typed">faultline run -- python train.py</span>
          </div>
          <p className="short-error">ModuleNotFoundError: No module named 'torch'</p>
          <div className="analysis-box" data-step={step}>
            <div className="analysis-title">
              <Icon name={step > 1 ? 'check' : 'diagnostic'} size={16} />
              {step > 1 ? 'ROOT CAUSE IDENTIFIED' : status.toUpperCase()}
            </div>
            {step > 1 && <p>PyTorch is missing from your active Python environment.</p>}
            {step > 2 && (
              <div className="suggestion">
                <span>Suggested resolution</span>
                <code>python -m pip install torch</code>
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="terminal-body error-log">
          <div className="command"><span className="prompt">$</span><span>python train.py</span></div>
          <div className="error-lines">
            <div>Traceback (most recent call last):</div>
            <div className="trace-indent">File "<span>workspace/train.py</span>", line 3, in &lt;module&gt;</div>
            <div className="trace-indent more">import torch</div>
            <div className="trace-error">ModuleNotFoundError: No module named 'torch'</div>
          </div>
          <p className="exit-text"><span>!</span> Process exited with code 1</p>
          <div className="command"><span className="prompt">$</span><span className="block-cursor" aria-hidden="true" /></div>
        </div>
      )}
      <figcaption className="terminal-status">
        <span role="status" className={diagnosed ? 'status-healthy' : 'status-error'}>
          <i aria-hidden="true" />{diagnosed ? status : 'Exit status 01'}
        </span>
        <span>Simulated output</span>
      </figcaption>
    </figure>
  );
}

export function Hero() {
  const track = useRef<HTMLElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const firstHeading = useRef<HTMLHeadingElement>(null);
  const secondHeading = useRef<HTMLHeadingElement>(null);
  const focusScene = useRef<Scene | null>(null);
  const currentScene = useRef<Scene>('failure');
  const measure = useRef({ top: 0, pin: 0, range: 0 });
  const [scene, setScene] = useState<Scene>('failure');

  useEffect(() => {
    const frame = panel.current;
    const wrapper = track.current;
    const header = document.querySelector('header');
    const platform = frame?.querySelector<HTMLElement>('.platform');
    if (!frame || !wrapper || !header || !platform) return;

    let animation = 0;
    let needsMeasure = true;

    function update() {
      animation = 0;
      if (!frame || !wrapper || !header || !platform) return;
      if (needsMeasure) {
        const headerHeight = header.offsetHeight;
        const demoHeight = frame.offsetHeight - platform.offsetHeight;
        const pin = Math.max(headerHeight - 27, Math.min(headerHeight, window.innerHeight - demoHeight));
        const top = window.scrollY + wrapper.getBoundingClientRect().top;
        measure.current = { top, pin, range: wrapper.offsetHeight - frame.offsetHeight };
        frame.style.setProperty('--panel-top', `${pin}px`);
        needsMeasure = false;
      }

      const { top, pin, range } = measure.current;
      const progress = Math.max(0, Math.min(1, (window.scrollY - top + pin) / Math.max(range, 1)));
      frame.style.setProperty('--camera', progress.toFixed(3));
      const nextScene = progress >= 0.28 ? 'diagnosis' : 'failure';
      if (currentScene.current !== nextScene) {
        currentScene.current = nextScene;
        setScene(nextScene);
      }
    }

    function schedule() {
      if (!animation) animation = window.requestAnimationFrame(update);
    }

    function remeasure() {
      needsMeasure = true;
      schedule();
    }
    const resize = new ResizeObserver(remeasure);
    resize.observe(frame);
    resize.observe(wrapper);
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', remeasure);
    resize.observe(header);
    update();

    return () => {
      resize.disconnect();
      window.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', remeasure);
      window.cancelAnimationFrame(animation);
    };
  }, []);

  useEffect(() => {
    if (focusScene.current === scene) {
      const heading = scene === 'diagnosis' ? secondHeading : firstHeading;
      heading.current?.focus({ preventScroll: true });
      focusScene.current = null;
    }
  }, [scene]);

  function goToScene(target: Scene, keyboard = false) {
    const { top, pin, range } = measure.current;
    const offset = target === 'diagnosis' ? range * 0.68 : 0;
    if (keyboard && target !== scene) focusScene.current = target;
    window.scrollTo({
      top: target === 'failure' ? top - (document.querySelector('header')?.offsetHeight ?? 0) : top - pin + offset,
      behavior: window.matchMedia(motionPreference).matches ? 'instant' : 'smooth',
    });
  }

  const diagnosed = scene === 'diagnosis';

  return (
    <section className="hero-track" ref={track} aria-label="See Faultline in action">
      <div className={`hero-panel${diagnosed ? ' diagnosed' : ''}`} ref={panel}>
        <div className="hero-main">
          <div className="hero-art" aria-hidden="true"><img src={terrain} alt="" fetchPriority="high" /></div>
          <div className="scope-grid" aria-hidden="true" />
          <div className="hero-inner page-width">
            <div className="hero-layout">
              <div className="hero-copy">
                <div className="eyebrow hero-eyebrow"><span className="signal"><Icon name="diagnostic" size={16} /></span> Terminal diagnostics</div>
                <div className="scene-copy">
                  <div className="scene scene-failure" inert={diagnosed} aria-hidden={diagnosed}>
                    <h1 ref={firstHeading} tabIndex={-1}>Something <em>broke.</em></h1>
                    <p>Your terminal shows the error. Understanding it is another story.</p>
                    <div className="hero-actions">
                      <button className="button primary" type="button" onClick={(event) => goToScene('diagnosis', event.detail === 0)}>
                        <Icon name="terminal" size={19} /> Meet Faultline
                      </button>
                      <a className="button secondary" href={repository} target="_blank" rel="noreferrer">
                        <Icon name="github" size={18} /> View on GitHub
                      </a>
                    </div>
                  </div>
                  <div className="scene scene-diagnosis" inert={!diagnosed} aria-hidden={!diagnosed}>
                    <h2 ref={secondHeading} tabIndex={-1}>Understand <em>the failure.</em></h2>
                    <p>Find the probable cause of a failed command and see what to try next.</p>
                    <div className="hero-actions">
                      <a className="button primary" href="#install"><Icon name="terminal" size={19} /> Install via npm</a>
                      <a className="button secondary" href={repository} target="_blank" rel="noreferrer">
                        <Icon name="github" size={18} /> Explore GitHub
                      </a>
                    </div>
                  </div>
                </div>
              </div>
              <div className="hero-visual">
                <span className="terminal-corner corner-tl" aria-hidden="true" />
                <span className="terminal-corner corner-br" aria-hidden="true" />
                <Terminal scene={scene} openDiagnosis={() => goToScene('diagnosis')} />
              </div>
            </div>
            <div className="hero-controls">
              <div className="scene-buttons" role="group" aria-label="Demo scenes">
                <button type="button" aria-pressed={!diagnosed} onClick={(event) => goToScene('failure', event.detail === 0)}>The failure</button>
                <button type="button" aria-pressed={diagnosed} onClick={(event) => goToScene('diagnosis', event.detail === 0)}>The diagnosis</button>
              </div>
              <span className="scroll-caption"><Icon name="mouse" size={17} /> {diagnosed ? 'Keep exploring' : 'Scroll to diagnose'}</span>
            </div>
          </div>
        </div>
        <div className="platform">
          <div className="platform-inner page-width">
            <span className="eyebrow">Works with</span>
            <span><Icon name="windows" size={17} /> Windows</span>
            <span><Icon name="package" size={18} /> Debian &amp; Ubuntu</span>
            <span><Icon name="terminal" size={18} /> Bash &amp; Zsh</span>
            <a href={`${repository}/blob/master/LICENSE`} target="_blank" rel="noreferrer">MIT licensed</a>
          </div>
        </div>
      </div>
    </section>
  );
}
