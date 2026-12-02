# E12 — drobne po próbie E11 (Dieta 0.8.1)

Zebrane 2026-12-02, **niezaczęte**. Przed kodem: plan etapu.

## E12a — kolejność posiłków w dniu
Śniadanie → II śniadanie → obiad → podwieczorek → kolacja, w każdym widoku dnia.
Dziś kolejność idzie z `planner.SLOTS` (`planner.py:39`): `breakfast, lunch, dinner, snack1, snack2`.
Do sprawdzenia w planie: czy `SLOTS` wpływa na generowanie planu (wtedy osobna kolejność tylko do wyświetlania)
i które widoki sortują po swojemu (Plan, Dziś, Bilans, własne posiłki).

## E12b — „Cofnij” przy zatwierdzonym planie
Przy świeżo zatwierdzonym planie „Cofnij” usuwa tylko wpisy z Cookidoo (`NOTICE_COOKIDOO_CLEANUP`,
`web/plan.py`), a plan zostaje „Zatwierdzony” — nazwa przycisku myli. Do ustalenia w planie: zmiana etykiety
w tym stanie (np. „Usuń z Cookidoo”) albo cofnięcie także zatwierdzenia.

## E12c — przepisy dla dzieci (BLW)
Planer wybrał przepis „(BLW, dla dzieci)” jako obiad dorosłych, skalowany do ok. 1,8 porcji. Filtr: takie
przepisy nie wchodzą do planu. Do ustalenia w planie: po czym rozpoznawać (tytuł, tagi, kategoria źródła) i czy
ulubione/ręcznie wybrane są wyjątkiem.

2026-12-02: realizowane razem w wydaniu 0.10.0 — patrz `docs/ROADMAP_0.10.0.md`.
