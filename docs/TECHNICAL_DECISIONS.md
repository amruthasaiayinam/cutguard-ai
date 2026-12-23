# Engineering decisions and limitations

## Decisions

1. **Evidence before verdicts.** FAIL only for measured violations (length,
   shape, container). Anything visual that isn't found is "not detected": a
   request to look, never proof of absence.

2. **CLIP proposes; it doesn't prove.** CLIP similarity is a ranking, not a
   probability. Measured: CLIP rated a chocolate-sauce pour above the real
   coffee machine for "Coffee preparation". So a pass needs:
   * consecutive frames (time);
   * winning against every other approved item (competition);
   * a moment inside one shot (context).
   With consent, a vision model then looks at the moment.

3. **Competing descriptions, not thresholds alone.** The old code scored each
   item on its own, so one waffle shot "matched" cutting and cooking. Making
   items compete for each frame fixed this, with no per-campaign tuning. The
   floor (0.28) was swept over 0.26–0.29 with stable results.

4. **Search with the guide's words and the parsed visual phrase together.**
   The parser's phrase is concrete but can drop the distinguishing word: it
   turned "Strawberry preparation – cooking" into "Strawberries being
   prepared". Using both fixed a missed recovery.

5. **Siblings share, then split.** Sub-items of one parent may both claim a
   shot; it goes to the one it matches better, and the other gets its next shot.
   * This applies to recovery suggestions only, which the creator confirms.
   * Reel verdicts never share, because sharing there could create a false pass.

6. **Shots are units.** Moments never cross a detected cut, and inserted clips
   are trimmed inside one shot. This removed a cutting → cooking → cutting
   flicker in the repaired reel.

7. **The vision check is consent-gated, structured and asymmetric.**
   * **Consent:** off by default; at most 3 stills per question; nothing is
     sent without consent (tested).
   * **Structured:** answers are Pydantic yes / no / unsure.
   * **Asymmetric:**
     * it can withdraw a pass ("not sure"), or confirm or move one;
     * it never invents a moment;
     * it is told which sibling item it must not confuse ("competing
       descriptions"), which fixed its "yes, cooking" answer for a cutting shot.

8. **Nothing goes into a reel unless checked or approved.**
   * Possible matches need the creator's explicit confirmation.
   * An item with nothing found gets no clip.
   * This fixed the original "same wrong footage" bug.

9. **Keep the soundtrack; say what that costs.** The reel's music plays
   straight through, which is better than jumps. The app states the resulting
   timing shift, silent tail and silent inserts before rendering.

10. **Honest final state.** The fixed reel is re-checked against every approved
    item. "Ready to post" appears only at 100%; otherwise it says "9 of 10
    confirmed" and lists what's left.

11. **The reel never searches itself.** It is excluded from its own raw-clip
    library by SHA-256, duplicates included.

12. **Restorable runs.** Every run stores its approved checklist and a
    path → asset map. Restore re-points evidence to wherever the same file was
    restored. Old runs without a checklist are skipped, not guessed.

13. **$0 hosting constraints shaped the design.** CPU-only PyTorch, a pinned
    offline CLIP, frame and OCR caches, one job at a time, and the Supabase free plan.

14. **Guard the parser's output.** On a re-parse the extraction model crossed two
    items' visual phrases (matcha ↔ coffee). `document_engine/targets.py` swaps a
    crossed pair back by word overlap with each item's own guide sentence, or
    falls back to the guide wording. It runs at parse time and again before every
    check, so checklists saved earlier are repaired too.

15. **Compare pictures with pictures, not with instructions.** "Show…",
    "Include a clear close-up of…" and "within the first 3 seconds" are stripped
    before CLIP sees the text.

16. **Hysteresis for suggestions, not verdicts.**
    * The case: the creator's new strawberry clip matched "cut or prepared"
      better than every other item, but at 0.26–0.30 (dark footage).
    * The rule: a suggestion may extend over owned frames down to 0.26 if it
      reaches 0.29 somewhere. Reel passes stay strict.
    * A vaguer "café atmosphere" shot peaking at 0.281 is not offered.

17. **Montages vs. look-alikes.**
    * Back-to-back matching shots stay one moment, because a fast montage of
      0.4 s cooking shots is still cooking.
    * They join only if their mean match differs by ≤ 0.03. Otherwise a much
      stronger shot stands alone: coffee machine 0.33 beside an iced-tea pour 0.27.
    * Sibling items are still offered shot by shot.

18. **Re-assign rotated phrases, not just swapped pairs.** A later parse shifted
    four visual phrases by one item, and the quotes were mismatched too.
    Phrases are now re-assigned greedily by cosine word overlap with each item's
    own description, with stemming so "cutting" matches "cut". The quotes are
    ignored for this. Guide parsing runs at temperature 0, so one guide gives one checklist.

19. **Nested items share; siblings divide.**
    * Nested: "strawberries cut or prepared" lies inside "strawberry cutting and
      cooking/sauce-making", so both may be offered the same take.
    * Siblings: "prep – cutting" vs "prep – cooking" still divide a take shot by shot.
    * Reel verdicts stay strict for both.

20. **An action filmed inside a required place keeps its frames.**
    * **Problem.** A place that is in every shot wins every frame on raw CLIP
      similarity. A pour filmed in front of the shop interior was never offered.
    * **Rule.** A frame also counts for an item when it is unusual for that item
      (z ≥ 1.5 against all footage in the job) and the item is clearly more
      unusual there than every rival (by ≥ 1.0).
    * **Look-alikes** are unusual on the same frames, so they still block each other.
    * **Robustness.** Results are identical for z 1.2–2.0 and margins 0.7–1.3.

21. **Close calls are decided on every frame, both ways.**
    * **Problem.** Within 0.01 of the floor, which of the 5-per-second samples
      land on the moment decides the verdict.
    * **What happens instead.** The moment is decoded at full frame rate and judged by:
      * the same floor and the same rivals;
      * a timing-independent minimum duration: *n* samples 0.2 s apart are
        guaranteed only for content lasting *n* × 0.2 s, so 0.4 s for an
        object and 0.6 s for an action.
    * **Both directions.** A borderline pass that doesn't hold up is withdrawn.

22. **Smart Repair stays within the brand's maximum length.**
    * **Order of trimming:**
      1. The tails of reel shots that show no brand item. Each shot keeps at
         least 0.5 s. Shots with any confirmed or possible evidence are never touched.
      2. Then the added clips, down to the 0.8 s minimum.
      3. If it still can't fit, nothing more is cut and the creator decides.
    * **Precision.** Trims are whole frames, rounded so the total really fits.
    * **Sound.** The music fades where the new video ends.

23. **Cuts to the exact frame.** Shot changes found on 0.2 s samples are refined
    to the frame where the picture changes, for raw clips and the reel. Inserts
    no longer start with a flash of the neighbouring shot.

24. **One FFmpeg input per piece.** A single decoded reel stream `split` into
    many pieces silently dropped frames. Inserted clips vanished and the
    picture froze. Each piece now has its own input with a fast seek.

25. **AI double-check (with consent) where CLIP can't decide.**
    * It looks at an item's *possible* reel moments when look-alikes never form a
      CLIP moment.
    * It names visual look-alikes in the question.
    * In the re-check of a fixed reel, it looks exactly where Smart Repair
      placed footage for each item. A pass still needs a clear "yes".

26. **The same footage is offered once.** Two moments in one shot both grow to
    that whole shot, so the duplicate is skipped and the next distinct moment
    is offered instead.

27. **CLIP alone never says "shown"; it says "likely".**
    * **Problem.** Checked against other campaigns' reels, CLIP passed 11 absent
      items: right category, wrong details.
    * **No CLIP-only fix.** Four generic negative-description rules (standard
      ImageNet/COCO vocabulary) failed to separate them.
    * **What happens now.** A visual item that only CLIP found is "Likely in your
      reel, please confirm" until either:
      * the creator presses "Yes, it's there"; or
      * the consent-gated vision check says a clear "yes".
    * **Carry-over.** Confirmations carry over to the fixed reel; Smart Repair
      never alters that footage.
    * **Not affected:** OCR-read text and measured checks.
    * **Trade-off.** One click per visual item without OpenAI, or about 4 vision
      calls per check with it.

28. **Opening windows are enforced in the double-check too.** Possible moments
    and vision-confirmed moments for "within the first N seconds" items must
    start inside the window.

## Known limitations

* **Look-alikes with vague wording.** With bare titles, CLIP still confuses
  pistachio with matcha, a waffle iron with a coffee machine, and cookie jars
  with a "café introduction". The parsed checklist avoids this; vision fixes 2 of 3.
* **The vision model can be too strict.** With bare titles it rejected a
  correct "finished waffle" (sauce still being added). It never creates a
  false pass, but it can ask the creator to look unnecessarily.
* **Decorative lettering** is read imperfectly ("Sweel" for "Sweet"), so it is
  reported as "partly readable", for review.
* **Similar shots.** CLIP can't separate dark cutting and cooking shots by
  itself; the vision check (with consent) does.
* **CLIP can't verify details.**
  * That's why visual items are "likely" until confirmed.
  * **Generic wording stays generic:** "café introduction" is satisfied by any
    café. Guides should name the brand.
* **Without OpenAI, confirmation is the creator's job:** one click per visual item.
* **The vision model varies between calls.** The same item can be "unsure"
  once and "yes" the next time.
* **Look-alikes need the double-check.** Two similar products that differ in one
  detail (filling vs topping) can't be confirmed by CLIP alone.
* **Thresholds.**
  * Floor 0.28, hysteresis 0.26/0.29 and shot joining 0.03 were checked on
    3 campaigns: 12 raw clips and 3 reels.
  * The values were not changed for the new ones.
  * That's still a small sample.
* **Evaluation size.** 3 campaigns, 22 graded items: measurements, not general
  accuracy.
* **Speed.** CPU only: a check takes about 20–25 s with caches, and a fix plus
  re-check about 130 s on 4K footage.
