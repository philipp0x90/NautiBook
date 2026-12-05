# NautiBook

Yes man

## Matériel

- **Raspberry Pi 5** avec Raspberry Pi OS (Bookworm) : il fait tourner NautiBook et le serveur Signal K à bord.
- **Pile d'horloge (RTC) : fortement recommandée.** Sans elle, le Pi perd l'heure à chaque coupure de courant ; sans Internet ni GPS, toutes les heures que NautiBook enregistre (lignes du journal, traces, baromètre, quarts) sont alors fausses jusqu'à la remise à l'heure.
  - Modèle : la pile officielle « Raspberry Pi RTC Battery » (rechargeable, lithium-manganèse ML-2020, prise JST), branchée sur le connecteur « BAT » de la carte, entre la prise USB-C d'alimentation et la première prise micro-HDMI.
  - Activer sa recharge : ajouter `dtparam=rtc_bbat_vchg=3000000` dans `/boot/firmware/config.txt`, puis redémarrer.
  - **Ne jamais activer la recharge avec une pile non rechargeable.**
- **Disque de sauvegarde** (Samsung T7) monté sur `/mnt/t7` : voir `backup.py`.
