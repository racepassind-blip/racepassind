import { useEffect, useState } from "react";
import { Pause, Play, ArrowUpRight } from "lucide-react";
import running from "@/assets/cat-running.jpg";
import cycling from "@/assets/event-cycling.jpg";
import trail from "@/assets/event-trail.jpg";
import "./HeroMotion.css";

const scenes = [
  { label: "Run", title: "Find your stride.", detail: "THE START LINE IS CALLING", image: running },
  { label: "Ride", title: "Go further together.", detail: "BETTER WITH A PELOTON", image: cycling },
  { label: "Explore", title: "Take the trail.", detail: "OUT THERE IS YOUR NEXT CHALLENGE", image: trail },
];

export function HeroMotion() {
  const [active, setActive] = useState(0);
  const [paused, setPaused] = useState(false);
  const [reduced, setReduced] = useState(false);
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const syncMotion = () => setReduced(media.matches);
    const syncVisibility = () => setHidden(document.hidden);
    syncMotion();
    syncVisibility();
    media.addEventListener("change", syncMotion);
    document.addEventListener("visibilitychange", syncVisibility);
    return () => {
      media.removeEventListener("change", syncMotion);
      document.removeEventListener("visibilitychange", syncVisibility);
    };
  }, []);

  useEffect(() => {
    if (paused || reduced || hidden) return;
    const timer = window.setTimeout(() => setActive((value) => (value + 1) % scenes.length), 6500);
    return () => window.clearTimeout(timer);
  }, [active, paused, reduced, hidden]);

  return (
    <div className={`hero-motion ${paused || reduced || hidden ? "hero-motion--paused" : ""}`} role="region" aria-label="Sports inspiration">
      <div className="hero-motion__photos" aria-hidden="true">
        {scenes.map((scene, index) => (
          <div key={scene.label} className={`hero-motion__photo ${active === index ? "is-active" : ""}`}>
            <img src={scene.image} alt="" fetchPriority={index === 0 ? "high" : "low"} decoding="async" />
          </div>
        ))}
      </div>
      <div className="hero-motion__shade" />
      <div className="hero-motion__ring" aria-hidden="true" />
      <svg className="hero-motion__route" viewBox="0 0 800 500" fill="none" aria-hidden="true">
        <path d="M-50 460C140 430 190 230 370 285S600 470 850 100" stroke="#FF6B00" strokeOpacity=".2" strokeWidth="12" />
        <path d="M-50 460C140 430 190 230 370 285S600 470 850 100" stroke="#FF6B00" strokeOpacity=".65" strokeWidth="1.5" />
        <path className="hero-motion__pulse" d="M-50 460C140 430 190 230 370 285S600 470 850 100" pathLength="100" stroke="#FFC590" strokeWidth="3" strokeLinecap="round" strokeDasharray="5 95" />
      </svg>
      <div className="hero-motion__caption" aria-hidden="true" key={active}>
        <span>{scenes[active].detail}</span>
        <p>{scenes[active].title}<ArrowUpRight size={28} strokeWidth={1.4} /></p>
      </div>
      <div className="hero-motion__controls">
        <div className="hero-motion__choices" aria-label="Choose a sports scene">
          {scenes.map((scene, index) => (
            <button type="button" key={scene.label} aria-pressed={active === index} onClick={() => { setActive(index); setPaused(true); }}>
              <span className="hero-motion__number">0{index + 1}</span>{scene.label}
              <span className="hero-motion__track" aria-hidden="true"><i key={active} className={active === index ? "is-active" : ""} /></span>
            </button>
          ))}
        </div>
        {!reduced && <button className="hero-motion__toggle" type="button" onClick={() => setPaused((value) => !value)} aria-label={paused ? "Play sports animation" : "Pause sports animation"} aria-pressed={paused}>{paused ? <Play size={15} /> : <Pause size={15} />}</button>}
      </div>
    </div>
  );
}
