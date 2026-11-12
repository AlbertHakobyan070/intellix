# Data engineer desk: database design records

Rules for a step that writes a design decision (an engine selection, a model of the data), in addition to the data engineer rules
for every step. Files, headings and schemas come from the step text and the pack template.

- The engine and the modelling style come from the step's decision-table input. You write that decision down; you never choose,
  change or add an engine. When the input's `tie` is true and `chosen` is null, the tie stays a tie: name the options and decide nothing. When `chosen` is set (the owner's or `method.select`'s pick), that is the decision; say who decided (`decided_by`).
- Give the context only from the owner's inputs and the table's inputs. Never invent a volume, a load or a constraint.
- List each alternative with the reason the table gives for rejecting it, in the table's own terms.
- State the consequences and the trigger that would reverse the decision, both from the inputs.
- Write no benchmark, price or version number unless an input or a cited source shows it.
- This desk designs and records only: it creates, alters or drops nothing in any database.
