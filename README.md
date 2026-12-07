# NautiBook

Yes man

## Matériel

- **Raspberry Pi 5** avec Raspberry Pi OS (Bookworm) : il fait tourner NautiBook et le serveur Signal K à bord.
  - **À l'installation du système (Raspberry Pi Imager), noter le mot de passe de l'utilisateur `pi`** et le garder à bord, avec le code de secours de l'Amiral : c'est le dernier recours si l'Amiral perd à la fois son mot de passe et ce code (`reset_admiral.py`, voir l'Aide › « Mot de passe oublié »). Sans lui, plus personne ne peut administrer NautiBook.
- **Pile d'horloge (RTC) : fortement recommandée.** Sans elle, le Pi perd l'heure à chaque coupure de courant ; sans Internet ni GPS, toutes les heures que NautiBook enregistre (lignes du journal, traces, baromètre, quarts) sont alors fausses jusqu'à la remise à l'heure.
  - Modèle : la pile officielle « Raspberry Pi RTC Battery » (rechargeable, lithium-manganèse ML-2020, prise JST), branchée sur le connecteur « BAT » de la carte, entre la prise USB-C d'alimentation et la première prise micro-HDMI.
  - Activer sa recharge : ajouter `dtparam=rtc_bbat_vchg=3000000` dans `/boot/firmware/config.txt`, puis redémarrer.
  - **Ne jamais activer la recharge avec une pile non rechargeable.**
- **Disque de sauvegarde** (Samsung T7) monté sur `/mnt/t7` : voir `backup.py`.
