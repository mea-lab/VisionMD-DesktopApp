import { useEffect, useRef, useState } from 'react';
import { adjustHandBox, fitHandBox, handBoxProposals } from './psHandBox';

export default function PSHandBox({task, taskIndex, frameIndex, frameKey, isPlaying, setTasks, svgRef, handleSize}) {
  const proposed=handBoxProposals(task?.data?.allLandMarks)[frameIndex];
  const saved=task?.data?.manual_ps_boxes?.[frameKey];
  const [draft,setDraft]=useState(null);
  const drag=useRef(null);
  const taskRef=useRef(task);
  const requestVersion=useRef(0);
  taskRef.current=task;
  const box=draft || saved || proposed;
  useEffect(()=>{setDraft(null);drag.current=null;},[taskIndex,frameIndex]);
  useEffect(()=>{
    const position=e=>{const svg=svgRef.current, point=svg.createSVGPoint();point.x=e.clientX;point.y=e.clientY;const ctm=svg.getScreenCTM();return ctm?point.matrixTransform(ctm.inverse()):null;};
    const move=e=>{if(!drag.current)return;const p=position(e);if(!p)return;const next=adjustHandBox(drag.current.box,drag.current.kind,drag.current.start,p);drag.current.latest=next;setDraft(next);};
    const end=async()=>{
      const d=drag.current;if(!d)return;drag.current=null;setDraft(null);
      if(!d.latest)return;
      const current=taskRef.current;
      const boxes={...current.data.manual_ps_boxes,[d.frameKey]:{...d.latest,baseline_angle:d.baseline}};
      // Migrate boxes saved by the previous version, using their original
      // landmark proposal as the baseline, rather than treating them as edits.
      const first=current.data.landmark_start_frame ?? Math.round(current.start*(current.data.landmark_fps || 1));
      for(const [key,box] of Object.entries(boxes)) {
        if(!Number.isFinite(box.baseline_angle)) {
          const proposal=fitHandBox(current.data.allLandMarks?.[Number(key)-first]);
          if(proposal)boxes[key]={...box,baseline_angle:proposal.angle};
        }
      }
      const version=++requestVersion.current;
      const sourceData=current.data;
      taskRef.current={...current,data:{...sourceData,manual_ps_boxes:boxes}};
      setTasks(previous=>previous.map((item,i)=>i===d.taskIndex && item.id===d.taskId?{...item,data:{...item.data,manual_ps_boxes:boxes,measures_stale:true,landmarkUpdateQuality:{status:'pending',message:'Recalculating the angle from the adjusted box…'}}}:item));
      try {
        const form=new FormData();form.append('json_data',JSON.stringify({task_name:current.name,start_time:current.start,end_time:current.end,task_data:sourceData,boxes}));
        const response=await fetch('http://localhost:8000/api/update_ps_box_angle/',{method:'POST',body:form});
        const result=await response.json();if(!response.ok)throw Error(result.detail || 'Recalculation failed.');
        if(version!==requestVersion.current)return;
        setTasks(previous=>previous.map((item,i)=>i===d.taskIndex && item.id===d.taskId?{...item,data:{...item.data,...result,featureEstimationQuality:result.featureEstimationQuality,measures_stale:false,landmarkUpdateQuality:{status:'success',message:'Angle and measures updated from the box. The 2-D rotation is an approximate correction; landmarks are unchanged.'}}}:item));
      } catch(error) {
        if(version!==requestVersion.current)return;
        setTasks(previous=>previous.map((item,i)=>i===d.taskIndex && item.id===d.taskId?{...item,data:{...item.data,measures_stale:true,landmarkUpdateQuality:{status:'failed',message:`Box saved, but the angle was not recalculated: ${error.message}. Adjust the box again to retry.`}}}:item));
      }
    };
    window.addEventListener('pointermove',move);window.addEventListener('pointerup',end);window.addEventListener('pointercancel',end);
    return()=>{window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',end);window.removeEventListener('pointercancel',end);};
  },[setTasks,svgRef]);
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
