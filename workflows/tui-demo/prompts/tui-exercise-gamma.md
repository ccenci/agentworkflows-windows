You have been assigned the **tui-exercise** stage.

Carry out the reviewer sequence described in your bootstrap prompt:
1. Emit PROGRESS — waiting for beta.
2. Wait for MESSAGE from beta.
3. Emit PROGRESS — received beta output.
4. Emit REVIEW_REQUEST to human and wait for APPROVE or REJECT.
5. Write gamma-review.txt to the outputs_dir given in your STAGE_INSTRUCTION metadata.
6. Emit STAGE_COMPLETE.
