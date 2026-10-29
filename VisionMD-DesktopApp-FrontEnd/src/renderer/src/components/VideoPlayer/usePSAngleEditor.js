import { useCallback, useRef } from 'react';
import { fitHandBox } from './psHandBox';

// One request coordinator for both box edits and branch offsets. Newer
// requests supersede older responses so quick edits cannot restore stale data.
export default function usePSAngleEditor(tasks, selectedTask, setTasks) {
  const taskRef=useRef(null), versions=useRef({});
  taskRef.current=tasks?.[selectedTask];
  return useCallback(async ({boxEdit, branchEdit, undoBranch})=>{
    const task=taskRef.current, index=selectedTask;
    if(!task?.data || !setTasks)return;
    const data=task.data, boxes={...data.manual_ps_boxes};
    if(boxEdit) boxes[boxEdit.frame]={...boxEdit.box,baseline_angle:boxEdit.baseline};
    const first=data.landmark_start_frame ?? Math.round(task.start*(data.landmark_fps || 1));
    for(const [key,box] of Object.entries(boxes)) if(!Number.isFinite(box.baseline_angle)) {
      const proposal=fitHandBox(data.allLandMarks?.[Number(key)-first]);
      if(proposal)boxes[key]={...box,baseline_angle:proposal.angle};
    }
    const branchEdits=[...(data.manual_ps_branch_edits || [])];
    if(branchEdit)branchEdits.push(branchEdit);
    if(undoBranch)branchEdits.pop();
    const version=(versions.current[task.id] || 0)+1;versions.current[task.id]=version;
    taskRef.current={...task,data:{...data,manual_ps_boxes:boxes,manual_ps_branch_edits:branchEdits}};
    const update=fn=>setTasks(previous=>previous.map((item,i)=>i===index && item.id===task.id?{...item,data:fn(item.data)}:item));
    update(old=>({...old,manual_ps_boxes:boxes,manual_ps_branch_edits:branchEdits,measures_stale:true,landmarkUpdateQuality:{status:'pending',message:'Recalculating the P/S angle…'}}));
    try {
      const form=new FormData();form.append('json_data',JSON.stringify({task_name:task.name,start_time:task.start,end_time:task.end,task_data:data,boxes,branch_edits:branchEdits}));
      const response=await fetch('http://localhost:8000/api/update_ps_box_angle/',{method:'POST',body:form});
      const result=await response.json();if(!response.ok)throw Error(result.detail || 'Recalculation failed.');
      if(versions.current[task.id]!==version)return;
      update(old=>({...old,...result,featureEstimationQuality:result.featureEstimationQuality,measures_stale:false,landmarkUpdateQuality:{status:'success',message:'P/S angle and measures updated. Box rotation corrections are approximate; landmarks are unchanged.'}}));
    } catch(error) {
      if(versions.current[task.id]!==version)return;
      update(old=>({...old,measures_stale:true,landmarkUpdateQuality:{status:'failed',message:`The correction was saved, but recalculation failed: ${error.message} Retry by adjusting a box or undoing a branch correction.`}}));
    }
  },[selectedTask,setTasks]);
}
