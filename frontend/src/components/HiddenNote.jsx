/**
 * HiddenNote: how many postings the "Hide no-sponsorship jobs" switch holds
 * back from the list beside it, with one click to show them. Nothing when it
 * holds back none.
 */
export function HiddenNote({ count, onShow, t }) {
  if (!count) return null;
  return (
    <span style={{display:"inline-flex",alignItems:"center",gap:8,fontSize:14,color:t.txM,fontWeight:600,whiteSpace:"nowrap"}}>
      <span>{count} hidden</span>
      <button type="button" onClick={onShow} aria-label="Show hidden jobs"
        style={{background:"none",border:"none",padding:0,color:t.ac,fontWeight:700,fontSize:14,fontFamily:"inherit",cursor:"pointer",textDecoration:"underline"}}>
        Show
      </button>
    </span>
  );
}
