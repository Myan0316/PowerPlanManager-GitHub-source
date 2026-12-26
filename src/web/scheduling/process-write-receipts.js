/* Read-only receipt qualification for the local process workbench.
 * These predicates never grant native authority or retain a write receipt.
 */
window.processWriteReceipts = (() => {
  const txStatuses = ["verified", "unchanged", "skipped", "failed", "unknown"];
  const validSet = (values, mode) => Array.isArray(values) &&
    (mode !== "affinity" || values.length > 0) &&
    values.every(n => Number.isInteger(n) && n >= 0 && n < 64) &&
    new Set(values).size === values.length;
  const same = (a,b,mode) => validSet(a,mode) && validSet(b,mode) &&
    a.length === b.length && a.every(n=>b.includes(n));
  const nativeMode = mode => mode === "cpuset" ? "cpu_sets" : mode;
  const knownMode = mode => mode === "cpuset" || mode === "affinity";

  function preview(response, scope, rows, requested, hidden) {
    if (!response || typeof response.write_available !== "boolean" ||
        !["ready","partial","unverified","blocked"].includes(response.status)) return null;
    if (response.status === "blocked") return {blocked:true};
    if (response.purpose !== scope.purpose || response.group_id !== scope.groupId ||
        response.target_count !== rows.length || response.hidden_count !== hidden ||
        !Array.isArray(response.targets) || response.targets.length !== rows.length ||
        new Set(response.targets.map(t=>t?.index)).size !== rows.length ||
        response.mode !== nativeMode(scope.mode)) return null;
    const evidence=rows.map((row,index)=>{
      const receipt=response.targets.find(t=>t?.index===index);
      const valid=response.status!=="unverified" && receipt && ["previewed","unchanged"].includes(receipt.status) &&
        receipt.pid===row.pid && receipt.creation_time===row.creation_time &&
        validSet(receipt.original,scope.mode) && same(receipt.requested,requested,scope.mode) &&
        (receipt.status==="unchanged" ? same(receipt.original,requested,scope.mode) : !same(receipt.original,requested,scope.mode));
      return {receipt,valid:!!valid};
    });
    const ready=response.status==="ready" && evidence.length>0 && evidence.length<=4 &&
      evidence.every(row=>row.valid) && evidence.some(row=>row.receipt.status==="previewed") &&
      response.write_available===true && typeof response.preview_token==="string" && /^[0-9a-f]{32}$/.test(response.preview_token);
    return {blocked:false,evidence,ready};
  }

  function transaction(response, rows, requested, mode, originals) {
    if(!response || !["verified","partial","unknown","not_applied","blocked"].includes(response.status))return null;
    if(response.status==="blocked"){
      if(!Array.isArray(response.targets)||response.targets.length!==0||!response.counts||
         Object.keys(response.counts).length!==txStatuses.length||
         txStatuses.some(key=>response.counts[key]!==0))return null;
      return {blocked:true,reason:response.reason};
    }
    if(!knownMode(mode)||!validSet(requested,mode)||!Array.isArray(originals)||
       originals.length!==rows.length||originals.some(value=>!validSet(value,mode))||!Array.isArray(response.targets)||
       response.targets.length!==rows.length||new Set(response.targets.map(r=>r?.index)).size!==rows.length ||
       !response.counts||txStatuses.some(key=>!Number.isInteger(response.counts[key])||
         response.counts[key]!==response.targets.filter(r=>r?.status===key).length))return null;
    const resolved=[];
    for(let i=0;i<rows.length;i++){
      const expected=rows[i], actual=response.targets.find(r=>r?.index===i);
      if(!actual||actual.instance_key!==expected.instance_key||actual.mode!==nativeMode(mode)||
         !txStatuses.includes(actual.status)||!same(actual.requested,requested,mode) ||
         (actual.pid!=null&&actual.pid!==expected.pid) ||
         (actual.creation_time!=null&&actual.creation_time!==expected.creation_time))return null;
      if(["verified","unchanged"].includes(actual.status)){
        if(actual.pid!==expected.pid||actual.creation_time!==expected.creation_time||
           !same(actual.original,originals[i],mode)||!same(actual.readback,requested,mode)||
           (actual.status==="unchanged"? !same(actual.original,requested,mode):same(actual.original,requested,mode)))return null;
      }
      resolved.push(actual);
    }
    const fulfilled=response.counts.verified+response.counts.unchanged;
    const expectedStatus=fulfilled===rows.length&&rows.length?"verified":fulfilled?"partial":response.counts.unknown?"unknown":"not_applied";
    if(response.status!==expectedStatus)return null;
    return {blocked:false,rows:resolved,counts:response.counts};
  }

  function restoreCandidate(response,row) {
    const mode=response?.mode==="cpu_sets"?"cpuset":response?.mode;
    if(!knownMode(mode)||response?.status!=="ready"||response.write_available!==true||
       response.instance_key!==row.instance_key||response.pid!==row.pid||response.creation_time!==row.creation_time||
       !validSet(response.first_original,mode)||!same(response.current,response.last_verified,mode)||
       same(response.first_original,response.current,mode))return null;
    return {mode,first:[...response.first_original],last:[...response.last_verified]};
  }

  return Object.freeze({preview,transaction,restoreCandidate});
})();
