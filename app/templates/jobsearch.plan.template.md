<!-- Used by: the job-search app's planner seat (the plan step), as the shape of its one reply.
     Loaded: by the seat hand-out (backend/app/jobsearch/writing/seats.py) at the Plan step of playbooks/jobsearch/build_packet.bpmn.
     Placeholders: none. Context keys: none. -->
key_duty: "15 words or fewer: what this employer has to get done and what makes it hard, in your own words."
claim:
  text: "One present-tense sentence: what the candidate does that meets the key duty."
  library: ["library line or block id"]
  master: ["master line id the requirement match gives for them"]
paragraphs:                               # in the letter's order, one story each
  - duty: "12 words or fewer: the duty of this posting the paragraph answers."
    block: "letter block id"
    library: ["library line id"]
    master: ["master line id"]
    checkable: "The one detail a reader could check, as the block or line states it."
first_step:
  action: "The first artifact or action, fitted to the key duty."
  from_block: "the block id whose work it borrows"
  tried_with: "who, only where the posting says; else empty"
  replaces: "what it takes over, only where the posting says; else empty"
left_out: ["a must-have nothing in the library backs"]
