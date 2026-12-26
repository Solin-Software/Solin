"""JW media language codes indexed by MEPS language number."""

# fmt: off
_CODES = (
    "E", "S", "X", "F", "I", "T", "O", "J", "AU", "AC", "AF", "AL",  # 0
    "AM", "AI", "A", "R", "AE", "AS", "IE", "AR", "BM", "AO", "BH", "BS",  # 12
    "BA", "AK", "OI", "BT", "EN", "BE", "IK", "BI", "LM", "BO", "BR", "BK",  # 24
    "BL", "BU", "CB", "CV", "CC", "CM", "CN", "CH", "CHP", "CG", "CK", "CW",  # 36
    "NM", "CT", "CY", "CR", "C", "B", "D", "DK", "MD", "DI", "DA", "ED",  # 48
    "EF", "ES", "ST", "EW", "FA", "FR", "FN", "FI", "GA", "GB", "GY", "GO",  # 60
    "G", "GL", "GI", "GU", "EG", "ND", "HK", "HA", "HW", "HY", "Q", "HR",  # 72
    "HV", "HI", "MO", "HO", "HU", "H", "IA", "IG", "IC", "ID", "IF", "AA",  # 84
    "IB", "IJ", "IL", "IN", "IU", "GC", "IR", "IS", "IT", "IV", "JA", "AH",  # 96
    "KL", "KJ", "KA", "KR", "KE", "KC", "KS", "KB", "KD", "KG", "KQ", "KU",  # 108
    "KK", "YW", "IY", "RU", "KI", "II", "KV", "KN", "KT", "KO", "OS", "KP",  # 120
    "UN", "KH", "WG", "KY", "KW", "LN", "LA", "LF", "LI", "L", "OM", "LC",  # 132
    "LU", "LG", "LY", "LK", "LB", "LH", "LW", "LO", "LS", "LV", "MS", "MC",  # 144
    "MU", "MG", "ML", "MY", "MT", "MI", "MN", "MA", "OL", "MW", "MR", "RE",  # 156
    "MQ", "MH", "MB", "CE", "ME", "UU", "MK", "MM", "NA", "NR", "OD", "NE",  # 168
    "NP", "MP", "NI", "NN", "N", "NU", "YM", "NY", "NZ", "OG", "OK", "OT",  # 180
    "PU", "PM", "PN", "PA", "ZN", "PR", "P", "PP", "PJ", "RA", "M", "OR",  # 192
    "RN", "RO", "RR", "U", "RT", "SA", "ZA", "SM", "SG", "SE", "SB", "ER",  # 204
    "SU", "SC", "CA", "SK", "SN", "V", "SV", "SP", "SO", "SR", "UK", "SD",  # 216
    "SW", "ZS", "Z", "TG", "TH", "AT", "TL", "TA", "TU", "SI", "TT", "CI",  # 228
    "TI", "TV", "TR", "OE", "TO", "TE", "SH", "TS", "TN", "TB", "TK", "VL",  # 240
    "TW", "K", "UB", "UD", "UR", "VE", "VT", "WA", "W", "WO", "XO", "YA",  # 252
    "YP", "YG", "Y", "YR", "ZU", "GK", "AY", "GE", "LD", "OA", "PK", "KIM",  # 264
    "BQ", "CQ", "AN", "CHS", "GJ", "GR", "KAM", "IP", "AB", "LT", "MZ", "MQN",  # 276
    "DU", "NG", "OV", "PL", "QU", "QC", "PS", "DM", "AW", "HM", "RD", "QI",  # 288
    "RHG", "RH", "RHS", "SHA", "AJ", "KAB", "KEK", "TAT", "BY", "GBA", "NV", "OB",  # 300
    "ON", "OU", "RM", "RV", "WL", "MIS", "AZ", "UG", "KZ", "AP", "DT", "EA",  # 312
    "NC", "KX", "LP", "AD", "KHK", "YK", "KHA", "MAR", "CU", "KAD", "JC", "KAN",  # 324
    "LAH", "KND", "ABK", "JL", "LIS", "ZR", "BB", "OSS", "FU", "PT", "LR", "KBY",  # 336
    "KBR", "BAL", "RDA", "KUK", "LE", "MAC", "UE", "SEN", "TJ", "UZ", "DR", "NW",  # 348
    "ET", "CO", "VI", "ZO", "PJN", "MOR", "NB", "DG", "FF", "KIN", "KIT", "LIN",  # 360
    "LOM", "ORR", "KIP", "BEL", "ALT", "BLN", "TM", "DO", "FO", "FD", "GN", "IBI",  # 372
    "IH", "TCR", "CRM", "SL", "SBO", "RI", "MSH", "NGK", "KSN", "REA", "GCS", "TOR",  # 384
    "KM", "LZ", "HE", "RCR", "EZ", "MAZ", "MOK", "TZE", "TZO", "UM", "ING", "MAA",  # 396
    "TRN", "NK", "GZ", "GMA", "WY", "FT", "BAK", "RDC", "FS", "MAY", "AV", "LAD",  # 408
    "ASL", "QUB", "TOB", "SKL", "TNK", "TOT", "VZ", "MTU", "PAA", "LHK", "HUV", "MX",  # 420
    "TJO", "AJR", "TSC", "ZPI", "ZPX", "ZPV", "ELI", "BTS", "TTP", "MRB", "CHL", "NHT",  # 432
    "POK", "TRH", "TRS", "MBK", "IGE", "QUA", "LSA", "AUS", "LSB", "BSL", "SCH", "LSC",  # 444
    "CSE", "DSL", "NGT", "SEC", "STD", "FID", "LSF", "DGS", "HDF", "ISL", "JSL", "KSL",  # 456
    "LSM", "NDF", "LSP", "SPE", "PDF", "LSQ", "RSL", "LSE", "LSV", "PH", "MWI", "LX",  # 468
    "MDI", "LSN", "RMS", "RMO", "NHG", "TLN", "NDA", "DGR", "TZU", "BLF", "GSL", "NOR",  # 480
    "NOS", "LJ", "QUN", "OC", "QSL", "NAG", "RWG", "AKA", "FLM", "KYH", "MON", "SNG",  # 492
    "WAM", "XV", "TSL", "VSL", "BSN", "ZSL", "LSL", "AGC", "AMZ", "CCM", "CCP", "CCT",  # 504
    "CHJ", "CHO", "CHT", "CLT", "CLX", "CMC", "CNT", "COR", "GRJ", "HCH", "HST", "IXC",  # 516
    "IXL", "JCL", "KAI", "KKP", "KLW", "LCN", "MTL", "MTZ", "MXG", "MXO", "MYO", "MZH",  # 528
    "NHH", "NHV", "OCL", "OTM", "PAI", "PAM", "PIM", "PPG", "NGM", "PPU", "SER", "TEC",  # 540
    "TP", "TPN", "TQ", "YQ", "ZQ", "PSL", "BEA", "LL", "LVA", "MSR", "OKP", "KUR",  # 552
    "SHU", "AGR", "SCR", "GMP", "KLK", "KSI", "ZPD", "ZPG", "ZPL", "ZPM", "ZPT", "ZPC",  # 564
    "DRG", "ISG", "KMK", "LAK", "LGP", "LUC", "TBN", "TWK", "TWS", "UZR", "MOU", "NNG",  # 576
    "SSL", "LTS", "CMG", "SNK", "SAS", "UGA", "GRF", "LWX", "MYG", "GZR", "WC", "JU",  # 588
    "SRM", "GIB", "INI", "SSU", "NZS", "BVL", "BRI", "CRB", "NBL", "NHC", "SWI", "CTC",  # 600
    "CTR", "OCS", "KUA", "BLS", "SBS", "WCS", "CYS", "CSL", "NGL", "PTJ", "SGS", "SBF",  # 612
    "CEC", "VGT", "LSG", "TTM", "RPN", "SZJ", "MXC", "MXN", "MXT", "SIL", "MSL", "ALQ",  # 624
    "JWK", "KMP", "MLP", "ORK", "YC", "YCS", "FSL", "NGB", "CBS", "OGS", "CIN", "CPC",  # 636
    "EMB", "MPD", "WCH", "SSP", "SHO", "KMY", "KUM", "IKN", "KNR", "UZA", "NAN", "WLN",  # 648
    "ACH", "AZA", "ADH", "FTL", "MKS", "MMB", "ODW", "SLM", "NBZ", "PIC", "XRC", "AHK",  # 660
    "HZJ", "JCR", "KRI", "MHK", "MLN", "SRI", "TMN", "CHN", "MWL", "TND", "RNY", "PLG",  # 672
    "QIS", "ABN", "ARO", "AKN", "AYW", "BAU", "GTN", "IBL", "KNY", "KWA", "MLG", "DAR",  # 684
    "NTU", "ABB", "ATI", "GUR", "MBD", "RMB", "TPR", "YCB", "NSL", "LMG", "BMU", "BNK",  # 696
    "KEM", "NTE", "NYU", "SOL", "WMO", "VRU", "HSL", "MKO", "MMA", "MME", "MMS", "MAP",  # 708
    "NEN", "SYL", "TKC", "BDY", "DGA", "MJK", "QIC", "QII", "QIP", "QIT", "HLA", "NKM",  # 720
    "SFC", "TCN", "WMA", "SHC", "ZAS", "CNO", "RGS", "SLS", "DWW", "BIM", "BUS", "RMG",  # 732
    "YON", "CPI", "MWM", "MKD", "LSU", "CAB", "IMN", "KAZ", "ALU", "BMB", "BDZ", "BSG",  # 744
    "DNS", "KYK", "LND", "MBL", "SGA", "SGM", "YAK", "YNS", "YMB", "SBR", "CGW", "KLZ",  # 756
    "GLC", "VLC", "ALS", "INS", "MYW", "GHB", "PMN", "PRA", "PME", "WRO", "YKP", "RDU",  # 768
    "KGL", "LGA", "MNN", "NGN", "TEK", "TPO", "RMN", "MAI", "MAJ", "MAN", "MAS", "CNL",  # 780
    "CNQ", "CNU", "CNV", "AMG", "GRZ", "TER", "MCS", "SUS", "MKE", "PMR", "QUH", "PLR",  # 792
    "SAR", "JAR", "RDE", "SLV", "KPM", "NKR", "LAS", "LLB", "RMP", "BTD", "SGR", "GRC",  # 804
    "KHN", "BZK", "DKA", "MGR", "XPA", "ALN", "ABU", "ADZ", "AMO", "ATN", "HSK", "TAL",  # 816
    "QUL", "GHS", "RMA", "LLO", "GAR", "GAA", "LTG", "TCH", "TMZ", "MXA", "MXM", "MXX",  # 828
    "MXP", "PQM", "SVN", "MGL", "IPN", "SIE", "LKT", "CBL", "TYW", "TEB", "AHN", "AYN",  # 840
    "DGB", "GNJ", "KSM", "KKB", "KUS", "SHW", "TMR", "LSS", "OTS", "TLY", "RMC", "SST",  # 852
    "ABE", "APM", "EFN", "EFS", "HNO", "LNK", "PMA", "BTA", "DMR", "ATY", "BNN", "PWN",  # 864
    "PYM", "RKI", "TRK", "YMI", "BTK", "MDR", "CHW", "TEW", "ARH", "MCG", "WNM", "PAZ",  # 876
    "CGA", "AJA", "CSC", "KMN", "NKY", "QIB", "SLN", "BSH", "OTE", "IAA", "KWN", "YNG",  # 888
    "CMU", "EZM", "AZG", "CRS", "LSI", "RML", "HSV", "SGH", "NKN", "MNO", "KRK", "RMR",  # 900
    "UBM", "SAL", "AMA", "KRY", "SPL", "DDL", "CKE", "GCR", "GNC", "YU", "QNJ", "ILA",  # 912
    "WNZ", "NGS", "URP", "CHH", "HPI", "MBA", "NGP", "OBL", "SYT", "SDQ", "TSO", "KSH",  # 924
    "SSN", "TYC", "MKL", "KTI", "MHM", "MHS", "MRJ", "SIR", "SIS", "SIG", "YN", "RMT",  # 936
    "FJS", "PLK", "MLS", "KPN", "KHM", "AJG", "AWA", "CGI", "CRE", "EMC", "EMP", "FBN",  # 948
    "GBM", "GG", "GNA", "HH", "INB", "KBV", "MNS", "NDL", "NFR", "PCM", "SYB", "TUO",  # 960
    "CHF", "CHD", "HMN", "KMB", "KLE", "KUY", "LGO", "MHL", "MGB", "PHN", "SRG", "XSW",  # 972
    "TBW", "TJU", "TLR", "WJW", "HWU", "KNM", "USL", "AEY", "TKL", "KRB", "TTR", "TTC",  # 984
    "CGM", "FGN", "CMT", "MTC", "EBR", "RME", "KRM", "GBN", "TIS", "LCE", "SCN", "HRV",  # 996
    "CHK", "CHG", "SVL", "CGS", "AYI", "GHM", "FFE", "BBA", "SSA", "NGE", "SIH", "SIK",  # 1008
    "SHD", "SHR", "TBT", "NMB", "RMK", "RMV", "BDG", "TSM", "IGN", "GRY", "CHQ", "BRW",  # 1020
    "RMX", "TTB", "PMO", "KEI", "TII", "NNS", "SHS", "QCC", "QCS", "NML", "KWS", "ESL",  # 1032
    "NDD", "TKN", "TWL", "URI", "WDU", "KDA", "KNG", "MIA", "MNG", "NKI", "SUU", "BKN",  # 1044
    "BWD", "ALK", "MNC", "JVN", "MNK", "MSK", "ZZN", "TLS", "ARS", "RMU", "HKI", "MPG",  # 1056
    "ITW", "WAN", "ABR", "CHC", "CNS", "LMB", "BFI", "BTN", "ETN", "EWN", "MKA", "BBE",  # 1068
    "MYN", "NJB", "PUN", "TWA", "JML", "TRF", "PPS", "CHE", "NNT", "SHH", "HMS", "APH",  # 1080
    "BFS", "CSN", "DYT", "BNJ", "BKK", "TNN", "AWN", "HMA", "LBM", "BBL", "MNT", "UTE",  # 1092
    "JJU", "RMH", "MGK", "NGO", "YBS", "GNU", "IUR", "MTN", "FCA", "MBO", "NNF", "MRH",  # 1104
    "KRA", "GLE", "NYG", "MTA", "TZL", "OMB", "KGG", "NGU", "STM", "WPH", "MNM", "NVC",  # 1116
    "MDH", "KBE", "KOC", "CRW", "PGW", "RMF", "BRM", "BUR", "EBA", "EGG", "EJH", "FLN",  # 1128
    "IKW", "KMW", "KNC", "KKR", "MBM", "YLA", "OBG", "TRW", "LMS", "ABJ", "AUR", "ADK",  # 1140
    "KLB", "LBI", "RWS", "SMS", "CGG", "HVU", "DKS", "MNI", "DND", "SND", "CTI", "ARQ",  # 1152
    "AJD", "ASR", "GNB", "CST", "TWD", "MTS", "LTN", "CQC", "CQE", "CQS", "DGI", "CRT",  # 1164
    "SWS", "WSL", "BLB", "OSC", "OSK", "MWN", "MKM", "PHM", "TKW", "KKL", "TWR", "RMM",  # 1176
    "MXE", "BMN", "DTM", "WMM", "CMS", "KRG", "CBE", "GBR", "TNC", "MLY", "HTM", "ARR",  # 1188
    "BGG", "BLL", "LNG", "DKE", "FTK", "GLA", "GLL", "RNB", "GHN", "KUH", "WLA", "LAU",  # 1200
    "ONJ", "NLG", "TKP", "VRS", "MIR", "CTW", "RNN", "LWC", "KNO", "LGD", "RNC", "CMK",  # 1212
    "PTN", "NMT", "HWI", "WMP", "QUM", "QUC", "QUS", "DTS", "MKY", "PPL", "RMI", "ZPA",  # 1224
    "ZPS", "BNW", "NSM", "PAO", "TEM", "RVC", "NHW", "TKM", "RVK", "CPL", "HWP", "KHW",  # 1236
    "KPO", "MSS", "BHJ", "MXI", "MXH", "QIX", "ACS", "NMK", "ALG", "CDG", "STN", "FNB",  # 1248
    "FNR", "HFJ", "KDV", "LNN", "MCT", "NDI", "NDR", "NNR", "BRS", "CSR", "CSS", "AYR",  # 1260
    "RRL", "RCK", "KDW", "KMR", "KLN", "MRU", "MTI", "RSC", "HSD", "UZH", "THS", "KVM",  # 1272
    "SGO", "MKQ", "LBS", "AHW", "TPH", "TPP", "KAA", "GIM", "TPT", "TPS", "BNS", "CNN",  # 1284
    "KHC", "NDN", "YNX", "GCE", "OCR", "CYP", "YCW", "WCR", "IUI", "NOJ", "SSK", "CLC",  # 1296
    "CLE", "BHM", "GDE", "MLM", "TRC", "RNG", "BJN", "VCR", "ANM", "AWD", "CGD", "CGR",  # 1308
    "DGO", "DZR", "DZ", "GRW", "KCC", "KGH", "NGA", "NGR", "NGD", "NYB", "NYR", "PNR",  # 1320
    "SDD", "SDO", "TLU", "CGH", "DZH", "NYI", "SDR", "NDW", "RNK", "PMT", "GJJ", "HXK",  # 1332
    "MPN", "NHL", "ACD", "FW", "NLN", "TFM", "NDV", "DGN", "SGL", "QCQ", "MTK", "KBL",  # 1344
    "MBN", "KLP", "HDY", "BSA", "ENW", "MQR", "BNM", "MNJ", "YKM", "TSF", "CBC", "NYL",  # 1356
    "GGS", "WRN", "ACC", "ACR", "OSR", "ENG", "OKW", "ASN", "YSL", "TMM", "TME", "TMW",  # 1368
    "HRM", "PJR", "TTS", "TNG", "GBG", "LKA", "RBH", "CYO", "KLG", "MNB", "KBB", "CML",  # 1380
    "KBK", "MRW", "NCW", "GRM", "BCM", "GRB", "KUI", "MDL", "MWR", "MNR", "NGG", "NLM",  # 1392
    "BHL", "KHB", "TLB", "PNT", "GLN", "KHL", "KRH", "LMD", "ODN", "NLS", "BKY", "MDO",  # 1404
    "SLP", "KFL", "MAF", "ERS", "CHX", "MMU", "SWK", "KBI", "RMY",  # 1416
)
# fmt: on
_NUMBERS = {code: number for number, code in enumerate(_CODES)}


def meps_to_lang(number: int, fallback: str = "E") -> str:
    return _CODES[number] if 0 <= number < len(_CODES) else fallback


def lang_to_meps(language: str) -> int:
    return _NUMBERS.get(language.upper(), 0)
