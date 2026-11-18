// Match the reviewed prototype: fit a directed rectangle to projected hand landmarks.
export function fitHandBox(points) {
  if (!Array.isArray(points) || points.length < 21 || !points.every(p => Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]))) return null;
  const wrist=points[0], index=points[5], middle=points[9], pinky=points[17];
  let ux=pinky[0]-index[0], uy=pinky[1]-index[1];
  const length=Math.hypot(ux,uy); if(length<1e-5)return null;
  ux/=length; uy/=length;
  let vx=-uy, vy=ux;
  if(vx*(middle[0]-wrist[0])+vy*(middle[1]-wrist[1])<0){vx=-vx;vy=-vy;}
  if(ux*vy-uy*vx<0){ux=-ux;uy=-uy;}
  const u=points.map(p=>p[0]*ux+p[1]*uy).sort((a,b)=>a-b);
  const v=points.map(p=>p[0]*vx+p[1]*vy).sort((a,b)=>a-b);
  const percentile=(arr,q)=>{const i=(arr.length-1)*q,lo=Math.floor(i),t=i-lo;return arr[lo]*(1-t)+arr[Math.ceil(i)]*t;};
  const u0=percentile(u,.02),u1=percentile(u,.98),v0=percentile(v,.02),v1=percentile(v,.98);
  const cu=(u0+u1)/2,cv=(v0+v1)/2;
  return {cx:ux*cu+vx*cv,cy:uy*cu+vy*cv,w:Math.max(16,(u1-u0)*1.12),h:Math.max(16,(v1-v0)*1.12),angle:Math.atan2(uy,ux)*180/Math.PI};
}
export function adjustHandBox(initial, kind, start, point) {
  if(kind==='move') return {...initial,cx:initial.cx+point.x-start.x,cy:initial.cy+point.y-start.y};
  if(kind==='rotate') return {...initial,angle:initial.angle+(Math.atan2(point.y-initial.cy,point.x-initial.cx)-Math.atan2(start.y-initial.cy,start.x-initial.cx))*180/Math.PI};
  const a=initial.angle*Math.PI/180,dx=point.x-initial.cx,dy=point.y-initial.cy;
  return {...initial,w:Math.max(10,2*Math.abs(dx*Math.cos(a)+dy*Math.sin(a))),h:Math.max(10,2*Math.abs(-dx*Math.sin(a)+dy*Math.cos(a)))};
}

// Match the prototype's two-branch temporal selection. The detected
// index-to-pinky direction is preferred, while brief 180° reversals are
// discouraged. Missing landmark frames break the sequence rather than
// inventing a box. This chooses a display proposal, never an angle correction.
const proposalCache = new WeakMap();
const circularDelta = (a,b) => ((a-b+180)%360+360)%360-180;
export function handBoxProposals(frames) {
  if (!Array.isArray(frames)) return [];
  const cached=proposalCache.get(frames); if(cached) return cached;
  const boxes=frames.map(fitHandBox);
  const directed=frames.map((points,i)=>boxes[i] ? Math.atan2(points[17][1]-points[5][1],points[17][0]-points[5][0])*180/Math.PI : null);
  let begin=0;
  while(begin<boxes.length) {
    if(directed[begin]===null){begin++;continue;}
    let end=begin+1;while(end<boxes.length && directed[end]!==null)end++;
    const cost=Array.from({length:end-begin},()=>[Infinity,Infinity]);
    const parents=Array.from({length:end-begin},()=>[0,0]);cost[0]=[0,1];
    for(let i=1;i<end-begin;i++)for(let state=0;state<2;state++){
      const options=[0,1].map(prev=>{
        const delta=circularDelta(directed[begin+i]+180*state,directed[begin+i-1]+180*prev);
        return cost[i-1][prev]+(delta/30)**2+(state!==prev?.5:0)+state*.3;
      });
      const best=options[0]<=options[1]?0:1;parents[i][state]=best;cost[i][state]=options[best];
    }
    let state=cost[end-begin-1][0]<=cost[end-begin-1][1]?0:1;
    for(let i=end-begin-1;i>=0;i--){
      boxes[begin+i]={...boxes[begin+i],angle:directed[begin+i]+180*state};
      if(i>0)state=parents[i][state];
    }
    begin=end;
  }
  proposalCache.set(frames,boxes);return boxes;
}
