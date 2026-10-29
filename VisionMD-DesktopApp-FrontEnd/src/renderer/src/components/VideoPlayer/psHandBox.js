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
