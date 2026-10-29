import { useEffect, useRef, useState } from 'react';
import { adjustHandBox, fitHandBox, handBoxProposals } from './psHandBox';

export default function PSHandBox({task, taskIndex, frameIndex, frameKey, isPlaying, onPSAngleEdit, svgRef, handleSize}) {
  const proposed=handBoxProposals(task?.data?.allLandMarks)[frameIndex];
  const saved=task?.data?.manual_ps_boxes?.[frameKey];
  const [draft,setDraft]=useState(null);
  const drag=useRef(null);
  const box=draft || saved || proposed;
  useEffect(()=>{setDraft(null);drag.current=null;},[taskIndex,frameIndex]);
  useEffect(()=>{
    const position=e=>{const svg=svgRef.current, point=svg.createSVGPoint();point.x=e.clientX;point.y=e.clientY;const ctm=svg.getScreenCTM();return ctm?point.matrixTransform(ctm.inverse()):null;};
    const move=e=>{if(!drag.current)return;const p=position(e);if(!p)return;const next=adjustHandBox(drag.current.box,drag.current.kind,drag.current.start,p);drag.current.latest=next;setDraft(next);};
    const end=()=>{
      const d=drag.current;if(!d)return;drag.current=null;setDraft(null);
      if(d.latest)onPSAngleEdit?.({boxEdit:{frame:d.frameKey,box:d.latest,baseline:d.baseline}});
    };
    window.addEventListener('pointermove',move);window.addEventListener('pointerup',end);window.addEventListener('pointercancel',end);
    return()=>{window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',end);window.removeEventListener('pointercancel',end);};
  },[onPSAngleEdit,svgRef]);
  if(!box || isPlaying)return null;
  const begin=(e,kind)=>{e.preventDefault();e.stopPropagation();const svg=svgRef.current, p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;const ctm=svg.getScreenCTM();if(!ctm)return;drag.current={kind,start:p.matrixTransform(ctm.inverse()),box,taskIndex,taskId:task.id,frameKey,baseline:saved?.baseline_angle ?? (saved ? fitHandBox(task.data?.allLandMarks?.[frameIndex])?.angle : proposed?.angle) ?? box.angle,latest:null};};
  const r=Math.max(3,handleSize*1.1), rotateY=-box.h/2-r*4;
  return <g transform={`translate(${box.cx} ${box.cy}) rotate(${box.angle})`} style={{pointerEvents:isPlaying ? 'none' : 'auto'}}>
    <rect x={-box.w/2} y={-box.h/2} width={box.w} height={box.h} fill="rgba(39,168,253,0.08)" stroke="white" strokeWidth={r/3} onPointerDown={e=>begin(e,'move')} style={{cursor:'move'}} />
    <line x1="0" y1={-box.h/2} x2="0" y2={rotateY} stroke="white" strokeWidth={r/3} pointerEvents="none"/>
    <circle cx="0" cy={rotateY} r={r} fill="white" stroke="#267baa" strokeWidth={r/3} onPointerDown={e=>begin(e,'rotate')} style={{cursor:'grab'}} />
    {[[-1,-1],[1,-1],[1,1],[-1,1]].map(([x,y],i)=><circle key={i} cx={x*box.w/2} cy={y*box.h/2} r={r} fill={['#f04444','#ffd234','#30a7ff','#49d684'][i]} stroke="white" strokeWidth={r/3} onPointerDown={e=>begin(e,'resize')} style={{cursor:'nwse-resize'}}/>)}
  </g>;
}
