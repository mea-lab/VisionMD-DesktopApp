import assert from 'node:assert/strict';
import {fitHandBox,adjustHandBox} from '../src/renderer/src/components/VideoPlayer/psHandBox.js';
const points=Array.from({length:21},(_,i)=>[20+(i%5)*5,30+Math.floor(i/5)*10]);
points[0]=[30,70];points[5]=[20,40];points[9]=[30,40];points[17]=[40,40];
const box=fitHandBox(points); assert(box && Number.isFinite(box.angle));
assert.equal(fitHandBox([]),null);
assert.deepEqual(adjustHandBox(box,'move',{x:0,y:0},{x:5,y:-3}),{...box,cx:box.cx+5,cy:box.cy-3});
const rotated=adjustHandBox({...box,angle:0},'rotate',{x:box.cx+10,y:box.cy},{x:box.cx,y:box.cy+10});
assert(Math.abs(rotated.angle-90)<1e-8);
const resized=adjustHandBox({...box,angle:0},'resize',{x:0,y:0},{x:box.cx+30,y:box.cy+20});
assert.equal(resized.w,60);assert.equal(resized.h,40);
console.log('PASS: hand-box fit, unavailable landmarks, move, rotate and resize');

// A brief landmark direction reversal should not swap colored corners.
const {handBoxProposals} = await import('../src/renderer/src/components/VideoPlayer/psHandBox.js');
const sequence=Array.from({length:9},()=>points.map(p=>[...p]));
[3,4].forEach(i=>{[sequence[i][5],sequence[i][17]]=[sequence[i][17],sequence[i][5]];});
const stable=handBoxProposals(sequence);
const delta=(a,b)=>Math.abs(((a-b+180)%360+360)%360-180);
assert(stable.every(Boolean));
assert(stable.slice(1).every((b,i)=>delta(b.angle,stable[i].angle)<1));
assert.equal(handBoxProposals(sequence),stable,'proposals are cached for playback');
const gaps=[sequence[0],[],sequence[1]];
assert.equal(handBoxProposals(gaps)[1],null);
// The legacy per-frame fit can turn by 180° when the wrist crosses the axis;
// the directed sequence keeps the same colored corners in this case.
const wristFlip=Array.from({length:5},()=>points.map(p=>[...p]));
wristFlip[2][0]=[30,10];
assert(delta(fitHandBox(wristFlip[1]).angle,fitHandBox(wristFlip[2]).angle)>170);
const wristStable=handBoxProposals(wristFlip);
assert(delta(wristStable[1].angle,wristStable[2].angle)<1);
console.log('PASS: temporal corner direction across landmark reversals and wrist-axis flips');
