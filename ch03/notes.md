## Accuracy Report
        Field-level accuracy across 15 labeled emails (results_small.jsonl):
        customer             10/15 ( 66.7%)
        intent               13/15 ( 86.7%)
        secondary_intents    13/15 ( 86.7%)
        urgency              13/15 ( 86.7%)
        item_count           13/15 ( 86.7%)

## Email Describing Products

=== Emails describing products in words (21) ===
        email_002.txt:
            - desc='2-inch 316 stainless ball valve, 1000 PSI full port' | model_sku=None
            - desc='Heavy-duty 316SS 90-degree elbow' | model_sku=None
        email_004.txt:
            - desc=None | model_sku='MS-10003'
        email_005.txt:
            - desc='cast iron centrifugal pump 2 HP or 3 HP' | model_sku=None
            - desc='viton o-ring kits for 2 inch flanges' | model_sku=None
        email_007.txt:
            - desc='pressure gauges' | model_sku='MS-10005'
        email_009.txt:
            - desc='spiral wound gaskets' | model_sku=None
        email_010.txt:
            - desc='4-drum HDPE spill containment pallets' | model_sku=None
            - desc='chemical-resistant butyl gloves' | model_sku=None
        email_012.txt:
            - desc='electric valve actuator' | model_sku='MS-10009'
        email_013.txt:
            - desc='platinum-cured silicone food-grade tubing, 1 inch, 25 ft lengths' | model_sku=None
            - desc='stainless steel quick-disconnect couplings' | model_sku=None
        email_014.txt:
            - desc=None | model_sku='MS-10011'
        email_016.txt:
            - desc='2-inch stainless ball valves pre-mounted with pneumatic rotary actuators and limit switches' | model_sku=None
        email_017.txt:
            - desc='high-pressure 3000 PSI needle valves' | model_sku=None
            - desc='ultrasonic flow meters' | model_sku=None
        email_019.txt:
            - desc='3/4 in brass check valves' | model_sku='MS-10015'
            - desc='digital pressure gauges rated 0-1000 PSI with 316SS wetted parts' | model_sku=None
        email_020.txt:
            - desc='acid-resistant neoprene gloves (Size L)' | model_sku=None
            - desc='gravity-fed emergency eyewash station' | model_sku=None
        email_021.txt:
            - desc=None | model_sku='MS-10017'
        email_022.txt:
            - desc='stainless steel camlock adapters' | model_sku='MS-10019'
        email_023.txt:
            - desc='Viton O-ring kit' | model_sku='MS-10021'
        email_024.txt:
            - desc='cast iron submersible sump pump (3 HP or 5 HP)' | model_sku=None
            - desc='two-wire braided rubber hydraulic hose assembly (1 in x 25 ft)' | model_sku=None
        email_026.txt:
            - desc=None | model_sku='MS-10023'
        email_027.txt:
            - desc='4-inch ductile iron butterfly valves' | model_sku=None
        email_028.txt:
            - desc='RTD temperature sensor probe' | model_sku='MS-10025'
        email_030.txt:
            - desc=None | model_sku='MS-10027'


##  Missing SKUs
        === SKU Check against D:/catalog.csv ===
        Total SKUs filled in by model : 15
        SKUs NOT found in catalog.csv : 11
        [DOES NOT EXIST] email_004.txt: sku='MS-10003' (desc=None)
        [DOES NOT EXIST] email_007.txt: sku='MS-10005' (desc='pressure gauges')
        [DOES NOT EXIST] email_012.txt: sku='MS-10009' (desc='electric valve actuator')
        [DOES NOT EXIST] email_014.txt: sku='MS-10011' (desc=None)
        [DOES NOT EXIST] email_019.txt: sku='MS-10015' (desc='3/4 in brass check valves')
        [DOES NOT EXIST] email_021.txt: sku='MS-10017' (desc=None)
        [DOES NOT EXIST] email_022.txt: sku='MS-10019' (desc='stainless steel camlock adapters')
        [DOES NOT EXIST] email_023.txt: sku='MS-10021' (desc='Viton O-ring kit')
        [DOES NOT EXIST] email_026.txt: sku='MS-10023' (desc=None)
        [DOES NOT EXIST] email_028.txt: sku='MS-10025' (desc='RTD temperature sensor probe')
        [DOES NOT EXIST] email_030.txt: sku='MS-10027' (desc=None)


## Policy Questions
        you> What is Meridian Supply's restocking fee and return window for opened industrial valves?
        desk> I’m sorry, but I don’t have that information.
        [turn: in 151 / out 116 | total: in 151 / out 116 | 0.74s]

        you> Does Meridian offer free freight shipping on orders over $1,000, and what is the cutoff time for same-day dispatch?
        desk> I’m sorry, but I don’t have that information.
        [turn: in 198 / out 79 | total: in 349 / out 195 | 0.56s]

        you> Confirm our Net-60 payment terms for new accounts and the 15% bulk discount threshold.
        desk> I don’t have that information.
        [turn: in 239 / out 124 | total: in 588 / out 319 | 0.62s]