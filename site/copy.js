document.querySelectorAll('.copy').forEach(b=>b.addEventListener('click',async()=>{
  try{await navigator.clipboard.writeText(document.getElementById(b.dataset.copy).textContent);b.textContent='COPIED';b.dataset.done=''}
  catch{b.textContent='SELECT IT'}
  setTimeout(()=>{b.textContent='COPY';delete b.dataset.done},2000)
}));
