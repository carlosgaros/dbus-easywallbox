# easyWallbox BLE dla Venus OS — 0.2.0

Sprawdzony na Venus OS **3.81**, MultiPlus GX, z firmware easyWallbox **1.2.66**. Sterownik komunikuje się bezpośrednio przez BlueZ i wystawia natywną usługę `com.victronenergy.evcharger.easywallbox_ble`. Nie wymaga ESP32 ani bibliotek instalowanych przez pip.

## Stan wdrożenia

Potwierdzono szyfrowane parowanie, uwierzytelnienie i ciągłe odczyty BLE oraz widoczność kafelka EVCS w natywnym GUI. Odczyt podczas weryfikacji: około **3,4 kW / 14,9 A**, limit **15 A**, stan ładowania, DPM wyłączone.

- Przykładowa konfiguracja: **AC-in** (`/Position=1`), po stronie sieci.
- Jedna faza zasilania: **L3**. Moc i prąd publikowane w `/Ac/L3/*`; L1 i L2 są zerowe.
- Nazwa: easyWallbox 7.4 kW; DeviceInstance: 40.
- Tryb ręczny i Auto dla nadwyżki wyłącznie L3. Scheduled jest odrzucany.
- Zmiana limitu 6–32 A ma sprawdzenie odczytem; zakres uwzględnia limit bezpieczeństwa ładowarki i lokalny MaxCurrent.
- START/STOP są zaimplementowane jako komendy natywne easyWallbox. Na testowanym firmware 1.2.66 STOP blokuje wznowienie bieżącej sesji do odpięcia i ponownego podłączenia kabla. START jest odsyłany, ale ładowarka pozostaje w pauzie; także aplikacja producenta nie przywraca sesji.
- Sterownik nie modyfikuje firmware ani limitu bezpieczeństwa; nie używa DPM do pauzowania.

GUIv2 standardowo pokazuje kafelek EVCS po prawej. Połączenie z „Obciążeniami AC” oznacza pozycję AC-in; ustawienie AC-out połączyłoby go z „Podstawowymi obciążeniami”. Samo położenie kafelka nie określa fazy.

## Energia i czas

**W tej wersji** energia oraz czas sesji są obliczane przez sterownik z kolejnych świeżych pomiarów. Całkowity licznik zaczyna się przy instalacji sterownika — nie jest historycznym licznikiem ładowarki. Przerwy w komunikacji nie są uzupełniane szacunkami. Stan liczników zapisuje się co minutę i przy poprawnym zatrzymaniu usługi. Licznik sesji zeruje się dla nowej sesji po co najmniej 60 s potwierdzonego odłączenia kabla. To ograniczenie względem oryginalnej stacji Victron.

## Pliki na MultiPlus GX

```text
/data/dbus-easywallbox/       kod, config.json, energy.json
/service/dbus-easywallbox     nadzorowana usługa
/data/log/dbus-easywallbox/   rotowane logi
/data/rc.local               wpis autostartu instalatora
```

Instalator zachowuje kopię rc.local i dopisuje własny autostart, pozostawiając istniejące wpisy.

Skopiuj config.example.json do config.json i uzupełnij własny MAC, kody P: i A: z QR, numer seryjny i usługę licznika. config.json ma uprawnienia 600 i jest ignorowany przez Git. Przykład zawiera wyłącznie puste pola i symbole zastępcze.

## Obsługa przez SSH

```sh
# Logi
tail -n 40 /data/log/dbus-easywallbox/current

# Stan
dbus -y com.victronenergy.evcharger.easywallbox_ble /Connected GetValue
dbus -y com.victronenergy.evcharger.easywallbox_ble /Diagnostics/Connection GetValue
dbus -y com.victronenergy.evcharger.easywallbox_ble /Diagnostics/CommandState GetValue

# Restart / zatrzymanie / wznowienie usługi (nie wysyła STOP do samochodu)
svc -t /service/dbus-easywallbox
svc -d /service/dbus-easywallbox
svc -u /service/dbus-easywallbox
```

Autostart jest skonfigurowany; nie restartowano całego MultiPlus GX w celu jego testu. Sterownik ponawia połączenie BLE po błędzie, lecz nie powtarza automatycznie zapisów sterujących. Po 20 s bez aktualnej telemetrii pomiary są unieważniane i sterowanie blokowane. Panel PC i aplikacja telefonu powinny pozostać rozłączone, gdy BLE obsługuje Venus OS.

## Walidacja i źródła

Osiem testów lokalnych sprawdza składanie ramek, interpretację odczytów, ograniczenia prądu i zachowanie liczników przy utracie połączenia. Na MultiPlus GX potwierdzono import modułów, uruchomienie usługi, parowanie i monitoring. W odchudzonej instalacji Venus OS nie ma modułu unittest; testy jednostkowe uruchomiono na PC.

- Protokół BLE: https://github.com/mihaistana/easywallbox
- Mapowanie telemetrii: https://github.com/paolofaz/Easywallbox---Esphome
- Interfejs EV i statusy: https://github.com/victronenergy/gui-v2

## Auto: L3 z minimum 1,8 kW

Oryginalne menu EV Venus OS pozostaje bez zmian; algorytm działa w sterowniku.

Wybór **Auto** uzbraja regulację. **Ręczny** przywraca ręczne ustawianie prądu. Po restarcie sterownika wraca tryb ręczny, więc sam restart lub aktualizacja nie uruchamia automatycznej zmiany limitu. Zmiana trybu jest odrzucana podczas potwierdzania poprzedniej komendy.

Źródło: `com.victronenergy.grid.YOUR_METER`, wyłącznie `/Ac/L3/Power` oraz `/Ac/L3/Voltage`. Dodatnia moc oznacza pobór z sieci, ujemna oddawanie. Aktualność sprawdzana jest według `/Connected`, właściciela usługi D-Bus i zmieniającego się `/UpdateIndex`; stała wartość mocy nie jest mylona z utratą komunikacji.

Obliczenie budżetu ładowania:

```text
budżet L3 = aktualna moc auta − moc pobierana z sieci na L3 − rezerwa 100 W
limit mocy = większa z wartości: 1800 W lub budżet L3
```

Uwzględnienie aktualnej mocy auta zapobiega liczeniu jego poboru dwukrotnie. L1, L2 i suma trzech faz nie uczestniczą w regulacji. Limit prądu jest wyliczany z napięcia L3 i ograniczany do lokalnego MaxCurrent oraz limitu bezpieczeństwa ładowarki, maksymalnie 32 A. W okolicach 230 V minimum wynosi około 7,9 A. To limit dostępny dla auta; rzeczywisty pobór zależy też od samochodu i stanu jego akumulatora.

Gdy PV nie wystarcza, auto może pobierać brakującą moc z sieci — brak nadwyżki **nie wysyła STOP**. Gdy licznik jest niedostępny lub nieaktualny, Auto rezygnuje ze zwiększania mocy z PV i używa wyłącznie minimum z ostatnim poprawnym napięciem (początkowo 230 V).

Zmiany prądu mają próg 0,5 A i odstęp co najmniej 15 s po potwierdzeniu poprzedniej operacji. Niewielkie chwilowe importy/eksporty są możliwe ze względu na opóźnienie licznika, BLE, reakcję auta i ten odstęp.

W Auto przycisk **Stop** rozbraja automat i wysyła natywne zatrzymanie. **Start** uzbraja go ponownie. Dla zatrzymanego podłączonego auta najpierw ustawiany i odczytywany jest limit, dopiero potem wysyłany START. Brak potwierdzenia blokuje dalsze automatyczne próby do ponownego wyboru Manual/Auto. Nadal obowiązuje ograniczenie easyWallbox dotyczące ponownego podłączenia kabla po niektórych poleceniach STOP. Utrata BLE nie powoduje powtarzania zapisów.

Diagnostyka jest dostępna pod `/Diagnostics/Solar/*`: moc sieci L3, napięcie, aktualność, budżet, docelowy prąd i moc, minimum oraz stan automatu. W trybie ręcznym również widać obliczony cel, lecz nie są wysyłane komendy regulujące prąd.

Siedem dodatkowych testów w `test_solar.py` obejmuje minimalną moc, uzupełnianie z sieci, uwzględnienie bieżącego poboru auta, zmiany napięcia, brak licznika i ograniczenie do 32 A.

## Znane ograniczenie DPM

Krótki test flagi DPM 0 → 1 → 0 został zaakceptowany przez testowane firmware, ale nie odblokował zatrzymanej sesji. To nie jest rozwiązanie problemu START/STOP. Instrukcja wymaga DPM Off bez zainstalowanego czujnika; sterownik nie emuluje czujnika.

## Kup mi piwo 🍺

Jeśli projekt Ci się przydaje, możesz [postawić mi piwo przez PayPal](https://paypal.me/carlosgaros). Dzięki za wsparcie dalszego rozwoju!
