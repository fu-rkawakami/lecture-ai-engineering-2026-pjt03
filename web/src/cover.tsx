import { useId } from "react";

// Original cover illustrations. The build contains no paper titles or source text.
export function Cover({ lecture }: { lecture: number }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const actions = [3, 6, 7, 8].includes(lecture);
  const ink = actions ? "#283d78" : "#104f45";
  const color = actions ? "#899eec" : "#62bd9a";
  const accent = actions ? "#ff9166" : "#ffbf50";
  const light = actions ? "#e0e7ff" : "#d5efde";
  return (
    <svg
      aria-hidden="true"
      className="cover"
      viewBox="0 0 280 200"
      preserveAspectRatio="xMidYMid meet"
      fill="none"
      stroke={ink}
      strokeWidth="2.2"
      strokeLinejoin="round"
      strokeLinecap="round"
    >
      <defs>
        <pattern id={id + "dot"} width="5" height="5" patternUnits="userSpaceOnUse">
          <circle cx="1" cy="1" r=".9" fill={ink} stroke="none" />
        </pattern>
        <pattern
          id={id + "stripe"}
          width="4"
          height="4"
          patternUnits="userSpaceOnUse"
          patternTransform="rotate(32)"
        >
          <path d="M0 0V4" strokeWidth="1" />
        </pattern>
        <filter id={id + "grain"}>
          <feTurbulence type="fractalNoise" baseFrequency=".8" numOctaves="3" stitchTiles="stitch" />
        </filter>
        <path id={id + "star"} d="M0-10C1-3 3-1 10 0 3 1 1 3 0 10-1 3-3 1-10 0-3-1-1-3 0-10Z" />
      </defs>
      <rect x="-360" y="-200" width="1000" height="600" fill={light} stroke="none" />
      <circle cx="142" cy="103" r="79" fill={color} opacity=".26" stroke="none" />
      <circle cx="213" cy="144" r="42" fill={"url(#" + id + "dot)"} opacity=".45" stroke="none" />
      <circle cx="58" cy="58" r="34" fill={"url(#" + id + "dot)"} opacity=".38" stroke="none" />
      <ellipse
        cx="140"
        cy="103"
        rx="117"
        ry="50"
        transform="rotate(-23 140 103)"
        strokeWidth="1.15"
        opacity=".62"
        strokeDasharray="3 5"
      />
      {actions ? (
        <>
          <g transform="translate(0 1)">
            <path d="M61 118C27 71 84 27 148 30L133 20M148 30L137 44" strokeWidth="3.4" />
            <path d="M218 76C254 124 193 175 129 170L147 181M129 170L141 154" strokeWidth="3.4" />
            <path d="M95 80L139 56 184 79 140 105Z" fill="#fffdf6" />
            <path d="M95 80V130L140 155V105Z" fill="#99aef8" />
            <path d="M140 105V155L184 129V79Z" fill={ink} />
            <path d="M95 80V130L140 155V105Z" fill={"url(#" + id + "stripe)"} />
            <path
              d="M118 118L109 112V101M118 118V133M118 118L128 124V112"
              stroke="#fffdf6"
              strokeWidth="3"
            />
            <path d="M164 91L164 116 196 133 216 121" stroke="#fef8e7" strokeWidth="3" />
            <path d="M184 126L196 133 216 121V110M118 68V56L96 43" strokeWidth="2.7" />
            <circle cx="164" cy="116" r="6" fill={accent} stroke="white" />
            <path d="M129 80l10-6 11 6-11 6Z" fill={accent} />
            <path d="M49 134l21-12 21 12-21 12Z" fill="#fff4e5" />
            <path d="M49 134v22l21 12v-22Z" fill={accent} />
            <path d="M70 146v22l21-12v-22Z" fill="#e8714d" />
            <path d="M172 46l19-11 19 11-19 11Z" fill="#faf8f3" />
            <path d="M172 46v21l19 11V57Z" fill={color} />
            <path d="M191 57v21l19-11V46Z" fill={ink} />
            <path d="M80 127l15-9M158 65l14-8" />
            <circle cx="93" cy="41" r="7" fill={accent} />
            <circle cx="217" cy="107" r="6" fill="#fff9ec" />
            <use href={"#" + id + "star"} x="72" y="85" fill={accent} />
            <use href={"#" + id + "star"} x="200" y="148" fill="#fff" />
          </g>
        </>
      ) : (
        <>
          <g transform="rotate(-10 125 100)">
            <rect x="71" y="47" width="99" height="119" rx="7" fill={ink} />
            <rect x="79" y="41" width="98" height="119" rx="7" fill={color} />
            <path
              d="M92 32H162L187 57V147Q187 153 181 153H92Q86 153 86 147V38Q86 32 92 32Z"
              fill="#fffdf5"
            />
            <path d="M162 32V51Q162 57 168 57H187" fill={color} />
            <path d="M101 49h36M101 57h23" strokeWidth="4.2" />
            <rect x="100" y="71" width="57" height="9" rx="1" fill={accent} stroke="none" />
            <path
              d="M101 76H152M101 88H170M101 98H159M101 109H169M101 119H171M101 131H145"
              strokeWidth="2.4"
            />
          </g>
          <path d="M189 131l10 10" strokeWidth="13" />
          <path d="M199 134l25 25a8 8 0 01-12 12l-25-25Z" fill={accent} />
          <path d="M193 149l10-10M213 169l10-10" />
          <circle cx="163" cy="104" r="39" fill={color} />
          <circle cx="163" cy="104" r="31" fill="#f7fff4" />
          <path d="M138 91h35M137 106h48M143 119h26" strokeWidth="3" />
          <path d="M145 104h31" stroke={accent} strokeWidth="10" strokeLinecap="butt" />
          <path d="M145 104h31" strokeWidth="2.8" strokeLinecap="butt" />
          <path d="M177 81q9 6 10 15" stroke="#7cbda8" strokeWidth="3" />
          <path d="M213 88l9-4M202 73l6-8M215 100h11" strokeWidth="2.4" />
          <use href={"#" + id + "star"} x="54" y="107" fill={accent} />
          <use href={"#" + id + "star"} x="191" y="37" fill="#fffdf5" />
          <circle cx="66" cy="55" r="4.5" fill={ink} />
        </>
      )}
      <g fill={ink} stroke="none">
        <circle cx="44" cy="142" r="2.6" />
        <circle cx="232" cy="58" r="3.2" />
        <circle cx="108" cy="180" r="2.2" />
        <circle cx="246" cy="104" r="2.1" />
      </g>
      <rect
        x="-360"
        y="-200"
        width="1000"
        height="600"
        filter={"url(#" + id + "grain)"}
        opacity=".09"
        stroke="none"
      />
    </svg>
  );
}
