# ICC Bot — 100 % automatique et gratuit

Scanne GOLD, NASDAQ, EUR/USD, GBP/USD, BTC toutes les 15 min, applique la méthode ICC
(biais 4H → BOS 1H → correction 38-79 % → pin bar/engulfing 15M, SL sous le swing, TP1/TP2/TP3, R/R ≥ 1:2)
et envoie une notification téléphone pour ENTRER et pour SORTIR (TP1, SL, TP3, CHoCH).

**Aucun ordre n'est passé : alertes seulement.** Pas un conseil financier.

## Réglages
- Session : 7 h – 16 h UTC, jours ouvrés. NASDAQ affiché mais sans alerte.
- Secrets du dépôt (Settings > Secrets and variables > Actions) : `NTFY_TOPIC` (nom de topic ntfy secret) et, en option, `OPENROUTER_API_KEY` (avis IA gratuit).
- Test local : `python3 icc_bot.py --dry`
