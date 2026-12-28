// The words for a password of words: common Dutch words, chosen for MVD and not copied from a list.
// Four to eight plain letters, no two that differ by one letter or sound alike, and none that another
// begins with. 2048 of them, so each word is 11 bits; tests/test_vault_words.py guards all of this.
export const WORDS = `
aambeeld aanbod aandacht aandeel aandrang aankomst aanleg aanloop aanrecht aanvang aanvoer aanzet
aardbei aardig aardolie abrikoos achttien acteur actie adem adres afdak afdruk afslag afspraak
afstand afvoer afwas agaat agenda akker akkoord alarm album alfabet allerlei amandel ambacht amber
ananas anijs anjer antenne antiek antilope antwoord apotheek appel april arcade archief arend aria
armband aroma artikel asfalt asperge atelier atlas atleet atoom augustus auto avocado avond
avontuur azijn azuur baai badeend badjas badkuip badpak bagage bakboord bakfiets bakje bakken
bakmeel baksteen balans balie balkon balletje balpen bamboe banaan banjo bank barak barbecue
barbier baret basis basket batterij bazaar bazuin bediende beeld begin begonia beige beitel beits
beker belang belboei beleid belofte beloning benzine berg bericht beroep beschuit bestand bestuur
betalen beton beuk beurs beweging bewijs bezem bezoek biet biljart biljet binding biologie
bioscoop biscuit bitter bizar bizon blaadje blad blaffen blauw blijheid blijven blik bloeien bloem
bloesem blokken blouse blussen bobbel bobslee bode boei boeket boekje boetiek bokking boksbal
bolero bolhoed bonbon bonsai bonus boon bootje bord borrel borstel bosbes bosrand bosuil boter
botsauto botvink bougie bouillon bout bouwen bovenop bowling braadpan braam braille branie breed
breien bretel brief bril broccoli broche broedsel broeikas broek broertje brommer brons brood
brouwer brug bruiloft bruin bruisen buffel buigen buikriem buizerd bulldog bumper bundel bunker
bureau burger buslijn buurhuis buurman buurt cabine cactus cadeau camping canvas caravan carnaval
cassette cavalier cavia cement centrum chalet chef chemie chocola chocomel chrysant cilinder
circus cirkel citaat citadel citroen citrus claxon club cola collega comfort compact compost
concert confetti contact controle couplet coupon cracker cultuur cursus daalder dadel dagboek
dageraad daglicht dahlia dakgoot dakpan dakraam daktuin damast dambord dame dammen danser dansles
dapper darten datum debat debuut december decibel decor deeg deelauto deelname deftig degelijk
dekbed deken dekking deksel delta denappel denim denkwerk depot dessert detail deuntje deur
diagram dialoog diamant dichtbij dichter dictee dienblad dienst diepte diepzee dierbaar dieren
digitaal dijk dille diploma dirigent distel dobber docent doel dokter dolfijn domein domino donder
donsje dooi doolhof doopvont doorgang dosis dossier douane douche draad draagtas draaien dragen
drempel dreumes dribbel driehoek drijven drinken dromen droog drop druif drukte druppel dubbel
duet duim duinpan duister duizend durven dutje duurzaam duwen dwars dweil dynamo echo editie
eekhoorn eend eenvoud eerbied eerlijk eerste eetkamer eetlepel eettafel effect egel eigen eilandje
eindpunt eiwit ekster eland elastiek elegant element elfje elleboog emmer emoe emoties energie
enkel enorm entree envelop erfgoed erker ernst ervaring erwt esdoorn espresso etage etalage eten
etiket etmaal etui evenaar examen excuus exotisch expert expres extra ezelsoor fabel fabriek
fagotist fakkel familie fanfare fantasie fauteuil favoriet fazant februari feestje fiets figuur
fijntjes filiaal film filosoof filter finale firma flacon flamingo flanel flensje fles flits
fluister fluit fluweel folie fontein forel formaat formeel formule fornuis forum fossiel foto
fraai fractie fragment framboos fresco friet fris frituur fruitig fuchsia functie gala galerij
galmen galop gang gapen garage garantie garde garnaal gastheer gastvrij gazelle gazon gebaar gebak
gebergte gebouw gebruik gedaan gedicht gedoe gedrag geduldig geest gegevens gehakt geheel geheim
geheugen gehoor gehucht geit gelaagd geldig geleerd gelei geluid geluk gember gemeente genezen
geniaal genieten genre geranium gerbera gerecht geschenk gespierd gesprek getal getuige geven
gevoel gewaad gewelf gewoon gezellig gezin gezond giechel gieter gigant gips giraffe gitaar
gitzwart glas glazen glazuur gletsjer glijbaan glijden glimlach glitter globaal globe gloed
glooiing glorie gnoom golfen gooien gordel gordijn gorilla goudvis grabbel graffiti graniet
grappig grashalm grasmat graven greep grendel grijper grijs grill grind grinnik groen groeve
grondig grootte grutto guitig gunst gymzaal haakje haan haarband haardos haarlok haastig hagedis
halfrond halfuur halsband halte hamster handbal handdoek handel handig handtas handvat hanenkam
hangmat hapje haring harken harmonie harnas harp hartig hartje haven havik hazelaar hechten heelal
hefboom heftruck hekwerk helft helium helling helm helpen hemd hemel hengel hengst herberg herder
herfst hersenen hertog heuvel hibiscus hinder hinkelen historie hobby hockey hoed hoepel hoestbui
hoeve hofje hollen hommel honderd honing honkbal hoofd hoog hooiberg hoorn hoorspel hopelijk
horizon horloge hotel houding houtduif houvast huid huifkar huisje huiskat huisraad huiswerk hulst
humeur humor hunebed huppelen husky huurauto hyacint ideaal idee idool iglo ijsbaan ijsbeer
ijskast ijspegel ijverig ijzel illusie imker import impuls index indigo indruk ingang inhoud
inkijk inkomen inktpot inktvis inktvlek inlegvel inpakken inrit insect insigne inslag instinct
inval invoer inwoner inzicht isolatie item ivoor jaar jaloezie januari jarig jasje jasmijn jeugd
jodelen jojo joker jolig jongen jongleur journaal jubel jubileum judo juli jungle jurist jurk
juweel juwelier kaarsvet kaartje kaas kabouter kachel kade kajak kajuit kalebas kalender kalf
kalkoen kamer kamille kamperen kampioen kampvuur kanaal kanarie kandij kaneel kano kantine
kantlijn kantoor kapitein kapsel kapstok karaf karakter karamel karate karper karretje kartel
karton karwei kasboek kassa kassei kastanje kasteel kastje katapult katern katoen katrol kauwgom
kazerne kegelen keizer kelder kenmerk keramiek kerkklok kermis kerrie kers ketchup ketel ketting
keuken keurig keuze kever kievit kiezel kijkdoos kikker kilo kimono kind kiosk kiwi klappen
klaproos klarinet klassiek klaver kleding kleed klei klepper kletsen kleur kleuter klif klimaat
klimmen klimop klimrek klink klok klomp kloof klooster klucht klusje klusser kluwen knaap knabbel
knal knapzak kneden knetter knie knijper knikken knippen knoest knoflook knoop knotwilg knuffel
knutsel kobalt koek koelkast koelte koets koffer koffie koken kokos kolibrie kolom kolonie komedie
komeet komiek komma kompas kompres koningin konvooi kookboek kookpot koolmees koolzaad koopman
koor koper kopje koplamp koppel kopstuk koraal korfbal kosmos kostbaar kostuum koudvuur kozijn
kraan krab kralen krant krater kreeft kreek krekel kriebel krijt kristal kroeg krokant kroket
krokodil krokus krom kroniek kroon kruidig kruimel kruipen kruising kruk kubiek kubus kudde kuiken
kuip kunstig kurkuma kussen kust kwadraat kwark kwartet kwartier kwast kweker kwik kwintet kwispel
laars laatst lachbui ladder ladekast lading laken lakmoes lamp landbouw landgoed landhuis landweg
langlauf langzaam lantaarn lasagne laser lasso laurier lavendel lawaai lawine ledikant leem
leerling leerzaam leesboek legende leguaan leiding leidraad lekkers lelie lenig lens lente lepel
leraar letter leuning levend lezen libel lichaam licht liedje lief liggen ligstoel lijster lijstje
limerick limiet limoen limonade linde liniaal linker linksaf linzen lipje locatie loempia loep
logboek logeren logica logo lokaal loket lolly loodlijn loods loopbaan loopbrug looppas lopen
lotus luchtbel luchtig lucifer luipaard lukken luxe maaltijd maand maatje macaroni machine machtig
madelief magazijn magneet magnolia mahonie majoor makelaar makreel mammoet manchet manege mango
manier mantel maquette marathon maretak markies markt marmer marmot mars masker massief mast
materie matglas matras matroos mazurka medaille medicijn meedelen meedoen meerkoet meerval mees
meetlat meetlint meeuw meisje melding melk melodie meloen memoires meneer mengsel mentor menu
merel merkbaar metaal meteoor methode metro meubel mevrouw middag midden midzomer mijlpaal
mijnheer mijter mikado mikken milieu miljoen mimosa mineraal minimaal minister minst minuut
mirakel mixer mobiel model modern modeshow moeder moedig moeite moeras moerbei moestuin mokka
molecuul molen mollig molshoop moment monnik monster montage morgen mossel mosterd motief motor
motregen motto mouw muesli muiltje muis munt museum musical muskaat muur muziek muzikant mysterie
naald naam naaste nabij nacht nadruk najaar namiddag narcis nasi nasleep natie natuur navraag
nectar nederig neerslag negentig neon nestelen nestkast netheid netjes netwerk neus neutraal nevel
nietje nieuw niveau noedels noorden noordzee noot normaal notaris noten notitie nougat novelle
november nuance nuchter nummer nuttig oase ober object oceaan ochtend octaaf octopus oefening
oester offerte okergeel oktober oldtimer oliebol olieverf olifant olijf omelet omgeving omslag
omtrek omweg onderweg ongeveer ontbijt onthaal ontwerp onweer oogappel ooglid oogst ooievaar
oorbel opbergen opblazen opbouw opdracht opening openlijk opera opgave opgewekt oplage oppas
opruimen opstaan optellen optie optimist optocht optreden opvallen opzoeken orakel oranje orchidee
orde ordner oregano orgel origami orkaan orkest ornament otter ouder oven overal overgang overhemd
overjas overkant overleg overloop ozon paal paasei paella pagina pagode pakket paleis paling
palmboom panfluit panorama panter papaja papegaai papier paprika papyrus parade paradijs paraplu
parasol parel parfum park partij partner pasfoto paspoort passage passer passie pasta pastel
pastille patat patrijs patroon pauze pech pedaal pedagoog peer pelgrim pelikaan pendel perceel
perfect periode persoon perzik petunia peuter pianist piano picknick pigment pijl pijnboom piloot
pincet pinda pingpong pioen pionier piraat piramide pistache piste pittig pivot pizza plaat
plafond plakband plakken planeet plank plantage plantje plasje plastic plateau platform platina
plechtig pleidooi plein plezier plint ploeg plons plotter pluche pluimvee pluk plumeau podium
poedel poetsen poging polka pollepel pols pompoen poncho pontje pony poolreis poolster poolvos
poort popcorn populair populier portaal portier portret positief postbode postduif poster potgrond
potlood prachtig prairie praktijk praline praten precies prei premie pretpark prettig prieel
prijzig prikbord prikje prikkel primeur principe prins prisma procent proces product proef proeven
profeet profiel prognose project prooi proost propje pruim publiek pudding puik puntmuts pupil
purper putter puzzel pyjama quota raadhuis raadsel raaf radar radiator radijs radio raffia raket
randje rapport rariteit rasp ratel rauwkost ravijn reactie rebus recept rechter recital reclame
record redenaar reeks refrein regen regio register reiger reisgids reiziger rekening rekstok
rendier rennen reptiel reserve respect retour revisie riant ribbroek richting ridder riem rijbaan
rijden rijnaak rijst rijtjes rijtuig ring riool risico ritme rits ritueel rivier robijn robot
robuust roede roeiboot roeien roer roest roffel roller rolluik rolstoel roltrap roman romp rond
room rooster rosbief rotonde route royaal roze rubber rubriek rugby rugwind rugzak ruimte ruiter
rumoer rups rustiek rustig saffier saffraan salade salami saldo salon sambal sandaal sandwich
sappig satijn sauna saus saxofoon scenario schaal schaats schaduw schakel scharrel schat scheepje
schelp schelvis schema schemer schepnet scherm schets schilder schip schoen schoffel schommel
school schort schotel schouder schrift schroef schudden schuif schuur scrabble seconde seizoen
selderij sensatie serie sering servet servies sfeer shirt sieraad sierlijk signaal simpel sirene
sjerp skelter skilift slaapzak slager slagroom slak slalom slang slapen slee sleuf sleutel slijpen
slim slinger slipper slof slokje sloot sluier sluis sluiten smal smaragd smederij smid smoking
smullen snaar snavel snede sneeuw snelheid snelweg snik snippers snoep snorkel snorren snuit
sociaal sofa solide solist solo sonate sonnet sorbet sorteren souvenir spaak spaarpot spade
spagaat spanning spar spatel specerij specht spectrum speelbal spek spelen spiegel spijker
spinazie spiraal spits splinter spoed spons spoor spreeuw spreuk springen sproeten sprokkel sprong
sprookje spruit stadhuis stalen stam stapel statief statig station steeg steenbok steiger stekker
stelten stempel stengel step sterk steun stevig stier stift stil stoel stofdoek stoffer stomp
stoppel storm strand strateeg streep streven strohoed stroop struik struinen student studeren
studie stuiver stuk stuurman subtiel succes suiker sukade symbool symfonie systeem taak taalgids
taart tablet tactiek taille talent tandarts tandem tandwiel tante tapijt tapir tarief tarwe taxi
techniek tegoed tekenen tekst telefoon tellen telraam tempo tennis tenor tentje terras terrein
terugweg teugel textiel theater thee thema theorie tiara ticket tiental tijdlijn tijdperk tijm
timmeren titel toast toekomst toendra toernooi toestel toeter toetje toilet tokkel tomaat tompoes
toneel tong tonijn topaas topvorm toren torso tosti totaal touwtje tovenaar traag tractor traditie
training traject tralie trap trein trekken triangel trio triplex troebel trommel trompet tropisch
trots trouw truffel trui truweel tuba tuin tulband tulp tunnel turbine turf turkoois turnen twaalf
tweede tweeling twijfel twijg twintig tyfoon typisch uien uitbouw uitgang uitje uitkijk uitleg
uitrit uitslag uitstel uitvoer uitzicht ukelele ultiem uniek uniform vaandel vaasje vaatdoek vader
vakantie vakman vakwerk valk vallei vanavond vangen vanille vanzelf varen veen veerman veerpont
veertien veertig veiling veldfles venster ventiel veranda verband verblijf verf vergiet verhaal
verkeer verkoper verlaten verlicht verlof vermaak vernis verschil verstand vertrek vervoer vest
veter viaduct vierkant vijftien vijftig vijg vijver villa vinden vinger vinyl violet violist
viooltje visite vislijn visnet vissen visserij visstick vitaal vitamine vitrine vlag vlakte vlecht
vleugel vlieg vlinder vloeiend vloer vlot vocht voeding voedsel voelen voertuig voetbal voetpad
volgorde voltooid voorjaar voornaam voorraad voorstel vooruit vork vrede vreugde vriendin vriezer
vrijdag vrijheid vroegte vrolijk vrucht vuil vuist vulkaan vulpen vuurkorf vuurpijl vuurwerk
waaier waakhond waakzaam waarde waarheid wachten wafel wagon walnoot wals walvis wandelen want
warmte wasbak wasbeer waslijn waslijst wasmand wassen wastafel water watje webben weefsel week
weelde weerwolf wegdek weide weiland wekker welkom wensen wereld werkbank werkdag wervel wesp
westen wezel wiel wijnfles wijnrank wijs wilg wimper windvaan winkel winnen winter wiskunde wissel
witlof woensdag woestijn wolf woonboot woonwijk worm worst wortel wrak wrijving wringer wuiven
yoghurt zaadje zaag zaaien zagen zakdoek zakgeld zaklamp zakmes zalm zandbak zanger zaterdag zebra
zeebries zeef zeegras zeehond zeemeeuw zeepbel zeester zeewier zeilboot zeilen zeldzaam zending
zenuw zeppelin zestig zigzag zijkant zilver zingen zithoek zitzak zoeken zoethout zolder zomer
zondag zone zonnig zorg zoutvat zucht zuiden zuidpool zuinig zuivel zuurkool zuurstof zwaan
zwaarte zwaluw zwart zwembad zwemmen zwemvest zweven
`.trim().split(/\s+/);
