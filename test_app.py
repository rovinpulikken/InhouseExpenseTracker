import os
import tempfile
import datetime
import pandas as pd
# pyrefly: ignore [missing-import]
import numpy as np
import database
from config import get_indian_fy, get_indian_quarter, get_indian_half_year, format_inr, format_inr_short
from database import (
    init_db,
    insert_expenses,
    get_expenses_df,
    delete_month_expenses,
    delete_expense,
    update_expenses_df,
    authenticate_user,
    create_user,
    update_user_password,
    update_user_role,
    get_all_users,
    delete_user,
    add_income_source,
    get_income_sources_df,
    delete_income_source
)
from cpi_data import calculate_cpi_inflation
from categorizer import auto_categorize_description, auto_categorize_records

# Isolate test suite DB so live data/expenses.db is NEVER touched or modified by test runs
os.environ["TURSO_DATABASE_URL"] = ""
os.environ["TURSO_AUTH_TOKEN"] = ""
database.get_turso_credentials = lambda: (None, None)
temp_db = tempfile.NamedTemporaryFile(suffix="_test.db", delete=False)
database.DB_PATH = temp_db.name
temp_db.close()

def test_strict_uploaded_date_enforcement():
    init_db()
    test_rows = [
        {"date": "2024-11-15", "category": "Shopping & Apparel", "description": "Explicit date row", "amount": 3500.0},
        {"date": None, "category": "Groceries & Provisions", "description": "Missing date row", "amount": 1000.0},
        {"date": "", "category": "Dining & Swiggy/Zomato", "description": "Empty date row", "amount": 500.0}
    ]
    inserted = insert_expenses(test_rows, source="Strict Date Test")
    assert inserted == 1
    print("✅ Strict uploaded date enforcement passed.")

def test_user_auth_and_management():
    init_db()
    delete_user("rahul")
    # Test default admin login
    admin = authenticate_user("admin", "admin1234")
    assert admin is not None
    assert admin["role"] == "Admin"
    
    # Test wrong password
    assert authenticate_user("admin", "wrongpwd") is None
    
    # Create new user
    ok, msg = create_user("rahul", "rahul123", "Rahul Sharma", "Member")
    assert ok
    rahul = authenticate_user("rahul", "rahul123")
    assert rahul is not None
    assert rahul["role"] == "Member"
    
    # Update password
    ok_pwd, _ = update_user_password("rahul", "newpwd456")
    assert ok_pwd
    assert authenticate_user("rahul", "newpwd456") is not None
    
    print("✅ User authentication & user management tests passed.")

def test_private_vs_family_visibility_scoping():
    init_db()
    # Add family expense and private expense for admin
    insert_expenses([
        {"date": "2025-05-10", "category": "Groceries & Provisions", "description": "Shared Family Groceries", "amount": 4000.0, "visibility": "Family"}
    ], source="Test", username="admin", visibility="Family")
    
    insert_expenses([
        {"date": "2025-05-12", "category": "Shopping & Apparel", "description": "Admin Secret Gift", "amount": 1500.0, "visibility": "Private"}
    ], source="Test", username="admin", visibility="Private")

    insert_expenses([
        {"date": "2025-05-15", "category": "Shopping & Apparel", "description": "Rahul Private Item", "amount": 2200.0, "visibility": "Private"}
    ], source="Test", username="rahul", visibility="Private")
    
    # Admin Family View (sees Family items + own items)
    df_admin_family = get_expenses_df(username="admin", view_mode="Family")
    descriptions_admin_fam = df_admin_family["description"].tolist() if not df_admin_family.empty else []
    assert "Shared Family Groceries" in descriptions_admin_fam
    assert "Rahul Private Item" not in descriptions_admin_fam
    
    # Admin Private View (sees only Admin Private items)
    df_admin_priv = get_expenses_df(username="admin", view_mode="Private")
    descriptions_admin_priv = df_admin_priv["description"].tolist() if not df_admin_priv.empty else []
    assert "Admin Secret Gift" in descriptions_admin_priv
    assert "Shared Family Groceries" not in descriptions_admin_priv
    
    # Rahul Private View (sees only Rahul Private items)
    df_rahul_priv = get_expenses_df(username="rahul", view_mode="Private")
    descriptions_rahul_priv = df_rahul_priv["description"].tolist() if not df_rahul_priv.empty else []
    assert "Rahul Private Item" in descriptions_rahul_priv
    assert "Admin Secret Gift" not in descriptions_rahul_priv

    print("✅ Private vs. Family visibility scoping tests passed.")

def test_inline_database_update():
    init_db()
    df = get_expenses_df(fy="FY 2024-25")
    assert not df.empty
    
    row_to_edit = df.iloc[0].to_dict()
    row_to_edit["expense_date"] = "2024-04-10"
    row_to_edit["description"] = "Updated Description via Editor"
    row_to_edit["amount"] = 9999.00
    
    updated_cnt = update_expenses_df(pd.DataFrame([row_to_edit]))
    assert updated_cnt == 1
    
    df_updated = get_expenses_df(fy="FY 2024-25")
    matched = df_updated[df_updated["id"] == row_to_edit["id"]]
    assert not matched.empty
    assert matched.iloc[0]["description"] == "Updated Description via Editor"
    assert matched.iloc[0]["amount"] == 9999.00
    print("✅ Inline database update & FY recalculation passed.")

def test_ml_auto_categorization():
    init_db()
    from categorizer import MLCategorizer, apply_ml_auto_categorization
    
    historical_samples = [
        {"description": "swiggy biryani dinner", "category": "Dining & Swiggy/Zomato"},
        {"description": "nandini milk 1L", "category": "Milk & Dairy"},
        {"description": "bescom power electricity bill", "category": "Utilities (Electricity/Water/Gas)"},
        {"description": "apollo medicine tablets", "category": "Healthcare & Medicines"}
    ]
    
    model = MLCategorizer()
    trained_count = model.train(historical_samples)
    assert trained_count == 4
    
    cat1, conf1, m1 = model.predict("swiggy food order")
    assert cat1 == "Dining & Swiggy/Zomato"
    
    cat2, conf2, m2 = model.predict("nandini milk packet")
    assert cat2 == "Milk & Dairy"
    
    test_df = pd.DataFrame([
        {"id": 9991, "description": "swiggy food order", "category": "Miscellaneous"},
        {"id": 9992, "description": "bescom electricity payment", "category": ""}
    ])
    
    updated_df, mod_cnt, t_cnt = apply_ml_auto_categorization(test_df, historical_samples, overwrite_all=False)
    assert mod_cnt == 2
    assert updated_df.iloc[0]["category"] == "Dining & Swiggy/Zomato"
    assert updated_df.iloc[1]["category"] == "Utilities (Electricity/Water/Gas)"
    
    print("✅ Machine Learning Auto-Categorization tests passed.")

def test_period_surge_analytics():
    init_db()
    from database import get_period_surge_analytics
    from categorizer import generate_ai_spend_rationalization
    
    surge_df, periods = get_period_surge_analytics(timeframe_type="Month-wise", selected_period=None, fy="FY 2024-25")
    assert not surge_df.empty
    assert "Period_Spend" in surge_df.columns
    assert "Baseline_Avg" in surge_df.columns
    assert "Surge_%" in surge_df.columns
    assert "Is_Anomaly" in surge_df.columns
    
    ai_advice = generate_ai_spend_rationalization(surge_df, timeframe_label="Month 2024-05")
    assert "summary" in ai_advice
    assert "recommendations" in ai_advice
    assert "total_potential_savings" in ai_advice
    
    print("✅ Period Surge Analytics & AI Spend Rationalization tests passed.")

def test_smart_suggested_budgets():
    init_db()
    from database import get_suggested_budgets, batch_set_category_budgets
    
    s_df = get_suggested_budgets(fy="FY 2024-25", target_total_monthly=90000.0)
    assert not s_df.empty
    assert "suggested_monthly" in s_df.columns
    assert "hist_monthly_avg" in s_df.columns
    
    recs = [
        {"category": "Groceries & Provisions", "monthly_limit": 25000.0, "annual_limit": 300000.0},
        {"category": "Utilities (Electricity/Water/Gas)", "monthly_limit": 8000.0, "annual_limit": 96000.0}
    ]
    cnt = batch_set_category_budgets("FY 2024-25", recs)
    assert cnt == 2
    print("✅ Smart Suggested Budgets & Batch Update tests passed.")

def test_investment_planner():
    from investment_planner import calculate_investment_plan, generate_ai_wealth_advice
    
    plan = calculate_investment_plan(age=30, current_savings=600000.0, monthly_investment_budget=25000.0, monthly_expenses=40000.0)
    assert plan["equity_pct"] == 80.0
    assert plan["investable_sip_monthly"] > 0
    assert 20 in plan["projections"]
    assert plan["projections"][20]["total_future_value"] > plan["projections"][20]["total_invested"]
    
    advice = generate_ai_wealth_advice(plan)
    assert "summary" in advice
    assert "key_takeaways" in advice
    print("✅ Investment & Wealth Portfolio Planner tests passed.")

def test_active_holdings_tracker():
    init_db()
    from database import insert_investment, get_user_investments_df, update_investments_df, delete_investment
    from investment_planner import generate_ai_portfolio_suggestions
    
    inv_id1 = insert_investment("admin", "Zerodha", "Equity (Stocks)", 100000.0, 2022, 140000.0)
    inv_id2 = insert_investment("admin", "SBI", "EPF", 200000.0, 2021, 230000.0)
    
    df = get_user_investments_df("admin")
    assert not df.empty
    assert len(df) >= 2
    assert "unrealized_gain" in df.columns
    assert "returns_pct" in df.columns
    
    df.loc[df["id"] == inv_id1, "current_value"] = 150000.0
    upd_cnt = update_investments_df(df)
    assert upd_cnt >= 1
    
    ai_suggestions = generate_ai_portfolio_suggestions(df)
    assert "summary" in ai_suggestions
    assert "recommendations" in ai_suggestions
    
    del_ok = delete_investment(inv_id1)
    assert del_ok is True
    print("✅ Active Investment Portfolio & Holdings Tracker tests passed.")

def test_statement_ingestion_and_segments():
    init_db()
    from statement_parser import identify_and_parse_statement
    from database import batch_insert_investments, get_user_investments_df
    from investment_planner import analyze_portfolio_segments, calculate_asset_allocation_drift
    
    csv_content = b"Symbol,Quantity,Avg Price,CMP,Category\nINFY,10,1400,1500,Equity\nHDFCMF,100,50,60,Mutual Fund\n"
    
    parsed = identify_and_parse_statement(csv_content, "icici_statement.csv")
    assert len(parsed) == 2
    assert parsed[0]["type"] == "Equity"
    assert parsed[1]["type"] == "Mutual Funds"
    
    cnt = batch_insert_investments(parsed, "admin", family_id=1)
    assert cnt == 2
    
    df = get_user_investments_df("admin")
    assert not df.empty
    
    segments = analyze_portfolio_segments(df)
    assert "Equity" in segments["asset_class"]
    assert "Mutual Funds" in segments["asset_class"]
    
    drifts = calculate_asset_allocation_drift(segments, {"Equity": 60.0, "Mutual Funds": 40.0})
    assert isinstance(drifts, list)
    
    print("✅ Statement Ingestion & Segment Analytics tests passed.")

def test_multi_family_data_isolation():
    init_db()
    import uuid
    from database import (
        create_family,
        get_family_by_code,
        join_family_by_code,
        insert_expenses,
        get_expenses_df,
        insert_investment,
        get_user_investments_df
    )
    
    uid = uuid.uuid4().hex[:6]
    u_a = f"sharma_admin_{uid}"
    u_m = f"sharma_member_{uid}"
    u_b = f"verma_admin_{uid}"
    
    # 1. Create Family A
    ok_a, msg_a, user_a = create_family("Sharma Household", u_a, "pass123", "Sharma Admin")
    assert ok_a is True, f"create_family A failed: {msg_a}"
    fam_a_id = user_a["family_id"]
    fam_a_code = user_a["family_code"]
    
    # 2. Join Family A with Member A
    ok_m, msg_m, user_mem = join_family_by_code(fam_a_code, u_m, "pass123", "Sharma Member")
    assert ok_m is True, f"join_family A failed: {msg_m}"
    assert user_mem["family_id"] == fam_a_id
    
    # 3. Create Family B
    ok_b, msg_b, user_b = create_family("Verma Household", u_b, "pass123", "Verma Admin")
    assert ok_b is True, f"create_family B failed: {msg_b}"
    fam_b_id = user_b["family_id"]
    assert fam_b_id != fam_a_id
    
    # 4. Add Expenses in Family A and Family B
    insert_expenses([
        {"date": "2024-05-10", "category": "Groceries & Provisions", "description": "Sharma Groceries", "amount": 15000.0, "visibility": "Family"}
    ], username=u_a, family_id=fam_a_id)
    
    insert_expenses([
        {"date": "2024-05-12", "category": "Rent & Housing", "description": "Verma Rent", "amount": 40000.0, "visibility": "Family"}
    ], username=u_b, family_id=fam_b_id)
    
    # 5. Verify Expense Data Isolation
    df_fam_a = get_expenses_df(fy="FY 2024-25", username=u_a, view_mode="Family", family_id=fam_a_id)
    df_fam_b = get_expenses_df(fy="FY 2024-25", username=u_b, view_mode="Family", family_id=fam_b_id)
    
    assert len(df_fam_a) >= 1
    assert "Sharma Groceries" in df_fam_a["description"].values
    
    assert len(df_fam_b) >= 1
    assert "Verma Rent" in df_fam_b["description"].values
    
    # 6. Verify Investments Data Isolation
    insert_investment(u_a, "Zerodha", "Equity", 50000.0, 2023, 60000.0, family_id=fam_a_id)
    insert_investment(u_b, "Groww", "Mutual funds", 100000.0, 2022, 120000.0, family_id=fam_b_id)
    
    inv_a = get_user_investments_df(family_id=fam_a_id)
    inv_b = get_user_investments_df(family_id=fam_b_id)
    
    assert len(inv_a) >= 1
    assert "Zerodha" in inv_a["platform"].values
    
    assert len(inv_b) >= 1
    assert "Groww" in inv_b["platform"].values
    
    # 7. Verify Super Admin Access Across All Families
    df_super_admin = get_expenses_df(fy="FY 2024-25", username="admin", view_mode="SuperAdmin", family_id=None)
    assert len(df_super_admin) >= 2
    assert "Sharma Groceries" in df_super_admin["description"].values
    assert "Verma Rent" in df_super_admin["description"].values
    
    print("✅ Multi-Family Workspace & Super Admin Data Isolation tests passed.")

def test_duplicate_detection():
    from database import init_db, insert_expenses, get_expenses_df, delete_expense
    import pandas as pd
    
    init_db()
    
    # We will simulate the behavior of detect_and_flag_duplicates here
    # since importing from app.py runs Streamlit.
    
    # Insert some initial data
    u = "testuser"
    f_id = 99
    
    insert_expenses([{
        "date": "2023-01-01",
        "category": "Food",
        "description": "Lunch",
        "amount": 500.0,
        "visibility": "Private"
    }], source="Test", username=u, visibility="Private", family_id=f_id)
    
    # Now simulate the imported file
    df_import = pd.DataFrame([
        {"date": "2023-01-01", "category": "Food", "description": "Lunch", "amount": 500.0},
        {"date": "2023-01-02", "category": "Transport", "description": "Taxi", "amount": 250.0}
    ])
    
    # 1. Fetch existing
    existing = get_expenses_df(fy="All FYs", username=u, view_mode="Private", family_id=f_id)
    existing_sigs = set()
    for _, row in existing.iterrows():
        sig = (str(row['expense_date']).strip()[:10], float(row.get('amount', 0)))
        existing_sigs.add(sig)
        
    dup_list = []
    imp_list = []
    for _, row in df_import.iterrows():
        sig = (str(row.get('date', '')).strip()[:10], float(row.get('amount', 0)))
        is_dup = sig in existing_sigs
        dup_list.append(is_dup)
        imp_list.append(not is_dup)
        
    df_import["duplicate_warning"] = dup_list
    df_import["import"] = imp_list
    
    assert df_import.iloc[0]["duplicate_warning"] == True
    assert df_import.iloc[0]["import"] == False
    
    assert df_import.iloc[1]["duplicate_warning"] == False
    assert df_import.iloc[1]["import"] == True
    
    print("✅ File Import Duplicate Detection test passed.")

def test_income_source_crud():
    init_db()
    # Add income sources
    id1 = add_income_source(username="admin", family_id=1, source_name="Primary Salary", income_type="Salary", amount=100000.0, frequency="Monthly")
    id2 = add_income_source(username="admin", family_id=None, source_name="Freelance", income_type="Freelance/Consulting", amount=25000.0, frequency="Monthly")
    id3 = add_income_source(username="rahul", family_id=2, source_name="Rental", income_type="Rental Income", amount=15000.0, frequency="Monthly")

    assert id1 > 0
    assert id2 > 0
    assert id3 > 0

    df_admin = get_income_sources_df(username="admin", family_id=1, view_mode="Family")
    assert any(df_admin["source_name"] == "Primary Salary")

    # Test deleting when family_id is None (Super Admin / Global scope)
    assert delete_income_source(id2, family_id=None) == True
    df_after_del2 = get_income_sources_df(username="admin", family_id=1, view_mode="All")
    assert not any(df_after_del2["id"] == id2)

    # Test deleting when family_id is provided
    assert delete_income_source(id1, family_id=1) == True
    df_after_del1 = get_income_sources_df(username="admin", family_id=1, view_mode="Family")
    assert not any(df_after_del1["id"] == id1)

    # Test deleting row with mismatched family_id (properly prevented)
    assert delete_income_source(id3, family_id=1) == False
    assert delete_income_source(id3, family_id=2) == True
    df_after_del3 = get_income_sources_df(username="rahul", family_id=2, view_mode="Family")
    assert not any(df_after_del3["id"] == id3)

    # Deleting already deleted item returns False
    assert delete_income_source(id1, family_id=1) == False
    assert delete_income_source(99999, family_id=1) == False

    print("✅ Income Source CRUD and Deletion tests passed.")

def test_free_text_retirement_milestones_and_override():
    import investment_planner
    user_input = "Use this inputs .. 1. I am 53 now (in another few days)... i have following expense monthly expense of 1.75 lakhs. fixed expense of 7 lakhs a year starting 2027 for daughters education. additinoal marriaghe expense of 50 lakhs in 2035 . all figures should be inflation adjusted. add stanadard medical expense required.. anything else needed suggest("
    
    parsed = investment_planner.extract_free_text_parameters(user_input, base_age=50, current_year=2026)
    
    assert parsed["detected_age"] == 53
    assert parsed["monthly_living_expense"] == 175000.0
    assert parsed["monthly_medical_expense"] == 25000.0
    assert len(parsed["milestones"]) == 5
    
    # Verify education milestones (4 years starting 2027)
    edu_milestones = [m for m in parsed["milestones"] if "education" in m["description"].lower()]
    assert len(edu_milestones) == 4
    for m in edu_milestones:
        assert m["amount"] == 700000.0
        assert m["source"] == "Retirement Vision (Free Text)"
    assert [m["calendar_year"] for m in edu_milestones] == [2027, 2028, 2029, 2030]
    assert [m["age"] for m in edu_milestones] == [54, 55, 56, 57]
    
    # Verify marriage milestone in 2035 at age 62
    marr_milestones = [m for m in parsed["milestones"] if "marriage" in m["description"].lower() or "child's marriage" in m["description"].lower()]
    assert len(marr_milestones) == 1
    assert marr_milestones[0]["amount"] == 5000000.0
    assert marr_milestones[0]["calendar_year"] == 2035
    assert marr_milestones[0]["age"] == 62
    assert marr_milestones[0]["source"] == "Retirement Vision (Free Text)"
    
    # Test Detailed Expense Plan generation with these milestones
    exp_plan = investment_planner.generate_detailed_retirement_expense_plan(
        current_age=53,
        retirement_age=60,
        base_monthly_expense=175000.0,
        additional_monthly_expense=25000.0,
        one_time_expenses=parsed["milestones"],
        user_context=user_input,
        inflation_rate=0.06
    )
    assert len(exp_plan["milestones"]) == 5
    assert any(m["description"].startswith("Daughters Education") for m in exp_plan["milestones"])
    assert any("Marriage" in m["description"] for m in exp_plan["milestones"])
    
    # Verify post-retirement reserve in calculate_retirement_corpus (Age 62 milestone when retiring at 60)
    ret_plan = investment_planner.calculate_retirement_corpus(
        current_age=53,
        retirement_age=60,
        current_savings=5000000.0,
        monthly_sip=100000.0,
        cagr_decimal=0.12,
        one_time_expenses=parsed["milestones"],
        additional_monthly_expense=25000.0,
        inflation_rate=0.06
    )
    assert ret_plan["post_ret_milestones_count"] == 1
    assert ret_plan["post_ret_milestones_reserve_needed"] > 0
    print("✅ Free-text retirement milestone extraction & conflict override tests passed.")

def test_cost_of_living_variations_and_bullet_prefix_isolation():
    import investment_planner
    
    variations = [
        "1. monthly living: 150,000",
        "1. monthly cost of living 150,000",
        "1. cost of living is 150,000",
        "1. cost of living at 150,000",
        "1. cost of living 150,000",
        "1. cost of living: 150,000",
        "1. living expense 150,000",
        "1. living expenses 150,000",
        "1. 150,000 a month",
        "1. 150000/month",
        "1. 150,000/mo",
        "1. 150,000 / month",
        "1. 1.5 lakhs a month",
        "1. 1.5L / mo",
        "1. 150k a month",
        "1. 150k/month",
        "1. cost of living is 1.5 lakhs",
        "1. cost of living 1.5 lakhs",
        "1. cost of living 1.5L",
        "1. cost of living of 150000",
        "1. living expense 1.5 lakhs",
        "1. living expenses 1.5L"
    ]
    
    for v_str in variations:
        res = investment_planner.extract_free_text_parameters(v_str, base_age=53)
        assert res["monthly_living_expense"] == 150000.0, f"Failed on: '{v_str}' -> got {res.get('monthly_living_expense')}"
        
        # Ensure detailed expense plan reflects 150,000 and never clamps to 1000.0
        exp_plan = investment_planner.generate_detailed_retirement_expense_plan(
            current_age=53,
            retirement_age=60,
            base_monthly_expense=res["monthly_living_expense"],
            user_context=v_str
        )
        assert exp_plan["base_monthly_today"] == 150000.0, f"Expected 150,000 but got {exp_plan['base_monthly_today']}"
        assert exp_plan["base_monthly_today"] != 1000.0
        
    print("✅ Cost of living 150,000 variations and numbered bullet isolation tests passed.")

def test_mutual_exclusive_expense_sources():
    import investment_planner
    
    free_text = "I am 53 now. Monthly living expense 1.75 lakhs. Fixed expense of 7 lakhs a year starting 2027 for daughters education. Marriage expense of 50 lakhs in 2035."
    table_milestones = [{
        "amount": 2000000.0,
        "age": 58,
        "description": "Home Renovation",
        "source": "One-Time Milestone Table"
    }]
    
    # Test Option A: Structured Data Entry Columns (ignore_free_text_overrides=True)
    exp_plan_a = investment_planner.generate_detailed_retirement_expense_plan(
        current_age=53,
        retirement_age=60,
        base_monthly_expense=60000.0,
        additional_monthly_expense=10000.0,
        one_time_expenses=table_milestones,
        user_context=free_text,
        inflation_rate=0.06,
        ignore_free_text_overrides=True
    )
    # Under Option A, free text should NOT override base living expenses or milestones
    assert exp_plan_a["base_monthly_today"] == 60000.0, f"Expected 60,000 but got {exp_plan_a['base_monthly_today']}"
    assert len(exp_plan_a["milestones"]) == 1
    assert exp_plan_a["milestones"][0]["description"] == "Home Renovation"
    assert exp_plan_a["milestones"][0]["amount_today"] == 2000000.0
    
    # Test Option B: Free-Text Vision (uses extracted parameters, table bypassed)
    parsed = investment_planner.extract_free_text_parameters(free_text, base_age=53)
    exp_plan_b = investment_planner.generate_detailed_retirement_expense_plan(
        current_age=parsed["detected_age"] or 53,
        retirement_age=60,
        base_monthly_expense=parsed["monthly_living_expense"] or 50000.0,
        additional_monthly_expense=parsed["monthly_medical_expense"] or 0.0,
        one_time_expenses=parsed["milestones"],
        user_context=free_text,
        inflation_rate=0.06,
        ignore_free_text_overrides=False
    )
    # Under Option B, parsed text living expenses and milestones are used
    assert exp_plan_b["base_monthly_today"] == 175000.0, f"Expected 175,000 but got {exp_plan_b['base_monthly_today']}"
    assert len(exp_plan_b["milestones"]) == 5
    assert not any(m["description"] == "Home Renovation" for m in exp_plan_b["milestones"])
    assert any("Marriage" in m["description"] for m in exp_plan_b["milestones"])
    
    print("✅ Mutual exclusive expense sources (Option A vs Option B) test passed.")

def test_option_b_full_resolution():
    import investment_planner
    
    user_prompt = "Use this inputs .. 1. I am 53 now (in another few days)... i have following expense monthly expense of 1.75 lakhs.   fixed expense of 7 lakhs a year starting 2027 for daughters education. additinoal marriaghe expense of 50 lakhs in 2035 . all figures should be inflation adjusted. add stanadard medical expense required.. anything else needed suggest"
    
    # Table data entered in Option A
    table_milestones = [{
        "amount": 1000000.0,
        "age": 55,
        "description": "Car Upgrade",
        "source": "One-Time Milestone Table"
    }]
    table_base_living = 25000.0
    table_recurring = 5000.0
    u_age = 50
    ret_age = 60
    
    # Simulate Option B mode selection
    is_free_text_mode = True
    parsed = investment_planner.extract_free_text_parameters(user_prompt, base_age=u_age)
    
    if is_free_text_mode:
        active_milestones = parsed["milestones"]
        calc_base_living_exp = float(parsed["monthly_living_expense"] or 50000.0)
        calc_recurring_exp = float(parsed["monthly_medical_expense"] or 0.0)
        calc_user_age = int(parsed.get("detected_age") or u_age)
        calc_ret_age = int(parsed.get("detected_retirement_age") or ret_age)
        active_user_context = user_prompt
        ignore_free_text = False
    else:
        active_milestones = table_milestones
        calc_base_living_exp = float(table_base_living)
        calc_recurring_exp = float(table_recurring)
        calc_user_age = int(u_age)
        calc_ret_age = int(ret_age)
        active_user_context = ""
        ignore_free_text = True
        
    assert calc_user_age == 53
    assert calc_base_living_exp == 175000.0
    assert calc_recurring_exp == 25000.0
    assert len(active_milestones) == 5
    assert not any(m["description"] == "Car Upgrade" for m in active_milestones)
    
    ret_plan = investment_planner.calculate_retirement_corpus(
        current_age=calc_user_age,
        retirement_age=calc_ret_age,
        current_savings=5000000.0,
        monthly_sip=50000.0,
        cagr_decimal=0.12,
        one_time_expenses=active_milestones,
        additional_monthly_expense=calc_recurring_exp,
        outstanding_debt=0.0,
        real_estate_value=0.0,
        inflation_rate=0.06
    )
    assert ret_plan["post_ret_milestones_count"] == 1 # 2035 Marriage (Age 62)
    assert ret_plan["post_ret_milestones_reserve_needed"] > 0
    
    exp_plan = investment_planner.generate_detailed_retirement_expense_plan(
        current_age=calc_user_age,
        retirement_age=calc_ret_age,
        base_monthly_expense=calc_base_living_exp,
        additional_monthly_expense=calc_recurring_exp,
        one_time_expenses=active_milestones,
        user_context=active_user_context,
        inflation_rate=0.06,
        safe_monthly_withdrawal=ret_plan["safe_monthly_withdrawal"],
        ignore_free_text_overrides=ignore_free_text
    )
    assert exp_plan["base_monthly_today"] == 175000.0
    assert len(exp_plan["milestones"]) == 5
    assert not any(m["description"] == "Car Upgrade" for m in exp_plan["milestones"])
    print("✅ Option B full resolution and Option A bypass test passed.")

def test_retire_at_55_statement_parsing():
    import investment_planner
    t = ("I want to retire at 55. Consider total monthly expense of 150,000.  fixed expense of  7lakhs from 2027 for 6 years "
         "and one time cost of 50 lakhs at 2035 and other standard expenses in line with getting older. "
         "family - wife and 2 kids - son age 22 and duaghter age 17")
    r = investment_planner.extract_free_text_parameters(t, base_age=52, current_year=2026)
    assert r["detected_retirement_age"] == 55
    assert r["monthly_living_expense"] == 150000.0
    assert r["monthly_medical_expense"] == 25000.0
    recurring = [m for m in r["milestones"] if "Yr" in m["description"]]
    assert len(recurring) == 6 and all(m["amount"] == 700000.0 for m in recurring)
    one_time = [m for m in r["milestones"] if m["calendar_year"] == 2035]
    assert len(one_time) == 1 and one_time[0]["amount"] == 5000000.0
    assert {f["role"] for f in r["family"]} == {"Son", "Daughter"}
    print("✅ Retire-at-55 free-text statement parsing test passed.")

def test_friendly_gemini_errors():
    from ai_errors import friendly_gemini_error
    raw503 = "503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand.', 'status': 'UNAVAILABLE'}}"
    msg = friendly_gemini_error(Exception(raw503), 3)
    assert "busy" in msg and "503" not in msg and "UNAVAILABLE" not in msg and "{" not in msg
    assert "limit" in friendly_gemini_error(Exception("429 RESOURCE_EXHAUSTED quota"))
    assert "API key" in friendly_gemini_error(Exception("400 API key not valid"))
    assert "went wrong" in friendly_gemini_error(Exception("weird"))
    print("✅ Friendly Gemini error mapping test passed.")

def test_academy_fallback():
    from academy_fallback import (fallback_new_session, fallback_next_question, fallback_record_answer,
                                  fallback_result, fallback_learning_path, MAX_QUESTIONS)
    from ai_errors import is_service_unavailable
    assert is_service_unavailable("503 UNAVAILABLE high demand")
    assert not is_service_unavailable("API key not valid")
    profile = {"monthly_income": 200000.0, "monthly_expense": 150000.0, "top_category": "Dining",
               "top_category_amount": 30000.0, "top_category_pct": 20.0, "total_debt": 500000.0,
               "portfolio_value": 1000000.0, "equity_pct": 60.0, "asset_classes": {}}
    for best, expect in ((2, "Advanced"), (0, "Beginner")):
        st_ = fallback_new_session(profile)
        seen = set()
        while True:
            q = fallback_next_question(st_)
            if q is None:
                break
            assert q["id"] not in seen
            seen.add(q["id"])
            idx = q["scores"].index(best)
            fallback_record_answer(st_, q, idx)
        assert len(st_["answers"]) == MAX_QUESTIONS
        assert fallback_result(st_)["final_score"] == expect
    # real figures appear in question text
    q = fallback_next_question(fallback_new_session(profile))
    assert "Dining" in q["text"] and "30,000" in q["text"]
    # works with an empty profile (generic wording)
    empty = fallback_new_session({"monthly_income": 0, "monthly_expense": 0, "top_category": None,
                                  "top_category_amount": 0, "top_category_pct": 0, "total_debt": 0,
                                  "portfolio_value": 0, "equity_pct": None, "asset_classes": {}})
    assert fallback_next_question(empty)["options"]
    path = fallback_learning_path({"knowledge_level": "Beginner", "location_preference": "Both",
                                   "investment_interests": ["Mutual Funds (Equity, Debt, Hybrid)", "Direct Stocks"],
                                   "total_monthly_income": 200000, "total_debt": 500000})
    names = [m["module_name"] for m in path["modules"]]
    assert path["source"] == "database" and len(names) == 4, names
    print("✅ Academy database fallback test passed.")


def test_algo_advisor():
    import pandas as pd
    from algo_advisor import (build_algo_advice, select_tier, classify_holding, evaluate_regime,
                              LARGE, FLEXI, MIDSMALL, DEBT, GOLD, EXCLUDED)
    assert select_tier("Aggressive", 35)[0] == "High"
    assert select_tier("Aggressive", 62)[0] == "Moderate"
    assert select_tier("Moderate", 72)[0] == "Low"
    assert select_tier("Conservative", 30, override="High")[0] == "High"
    assert classify_holding({"investment_type": "PPF"}) == DEBT
    assert classify_holding({"investment_type": "Real Estate"}) == EXCLUDED
    assert classify_holding({"investment_type": "Gold / Sovereign Gold Bonds (SGB)"}) == GOLD
    assert classify_holding({"investment_type": "Mutual funds", "resolved_name": "UTI Nifty 50 Index Fund"}) == LARGE
    assert classify_holding({"investment_type": "Equity (Stocks)", "market_cap": "Small Cap"}) == MIDSMALL
    assert classify_holding({"investment_type": "Mutual funds", "resolved_name": "XYZ Flexi Cap Fund"}) == FLEXI

    df = pd.DataFrame([
        {"investment_type": "Equity (Stocks)", "description": "SMALLCO", "market_cap": "Small Cap", "current_value": 600000, "returns_pct": -20},
        {"investment_type": "Mutual funds", "resolved_name": "Nifty 50 Index Fund", "current_value": 200000, "returns_pct": 12},
        {"investment_type": "PPF", "current_value": 100000, "returns_pct": 7},
        {"investment_type": "Real Estate", "current_value": 5000000, "returns_pct": 30},
    ])
    res = build_algo_advice(df, "Conservative", 40, 20000, None)
    assert res["tier"] == "Low" and res["total_value"] == 900000 and res["excluded_value"] == 5000000
    acts = {h["Holding"]: h for h in res["holding_actions"]}
    assert acts["SMALLCO"]["Action"] == "SELL / TRIM" and acts["SMALLCO"]["Amount"] > 0
    assert any(b["Sleeve"] == GOLD and b["Amount"] > 0 for b in res["buys"])
    assert any(b["Sleeve"] == DEBT for b in res["buys"])
    assert abs(sum(x["Monthly ₹"] for x in res["sip_plan"]) - 20000) < 1
    assert res["summary_lines"] and "SELL / TRIM" in " ".join(res["summary_lines"])

    # regime triggers
    low = evaluate_regime({"available": True, "nifty": 80, "dma200": 100, "drawdown_pct": 12, "drop_10d_pct": 1, "vix": 15}, "Low")
    assert low["freeze_equity"]
    mod = evaluate_regime({"available": True, "nifty": 80, "dma200": 100, "drawdown_pct": 3, "drop_10d_pct": 1, "vix": 15}, "Moderate")
    assert mod["halve_equity"]
    high = evaluate_regime({"available": True, "nifty": 90, "dma200": 80, "drawdown_pct": 9, "drop_10d_pct": 9, "vix": 25}, "High")
    assert high["deploy_tranches"] == 3 and high["vix_shift"]
    # frozen equity buys in Low tier
    df2 = pd.DataFrame([{"investment_type": "PPF", "current_value": 1000000, "returns_pct": 7}])
    r2 = build_algo_advice(df2, "Conservative", 40, 0, {"available": True, "nifty": 80, "dma200": 100, "drawdown_pct": 12, "drop_10d_pct": 1, "vix": 15})
    assert any(b["Sleeve"] == LARGE and b["Amount"] == 0 for b in r2["buys"])
    assert build_algo_advice(pd.DataFrame(), "Moderate")["error"]
    print("✅ Algorithmic advisor test passed.")


def test_auto_calculate_age_and_lock_dob():
    import datetime
    from database import init_db, delete_user, create_user, update_user_profile, authenticate_user
    init_db()
    delete_user("dobtestuser")
    delete_user("admindobuser")
    
    ok, msg = create_user("dobtestuser", "testpwd123", "DOB Test User", "Member")
    assert ok
    ok_adm, msg_adm = create_user("admindobuser", "adminpwd123", "Admin DOB User", "Admin")
    assert ok_adm

    # Member user initially has empty dob
    u = authenticate_user("dobtestuser", "testpwd123")
    assert u is not None
    assert u.get("dob") == ""

    # First time setting DOB: sets DOB and auto-calculates age
    birth_date = datetime.date(1994, 6, 15)
    today = datetime.date.today()
    expected_age = max(0, today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day)))

    res = update_user_profile("dobtestuser", {
        "dob": birth_date.isoformat(),
        "age": expected_age
    })
    assert res

    u_after = authenticate_user("dobtestuser", "testpwd123")
    assert u_after["dob"] == "1994-06-15"
    assert u_after["age"] == expected_age

    # Permission logic check: Regular Member with DOB already set cannot edit DOB
    is_dob_set = bool(u_after["dob"])
    is_admin_or_super = (u_after["username"] == "admin" or u_after.get("role") in ["Admin", "Super Admin"])
    can_edit_dob = is_admin_or_super or (not is_dob_set)
    assert not can_edit_dob  # Regular member cannot edit DOB once set

    # Admin user can always edit DOB even if already set
    u_admin = authenticate_user("admindobuser", "adminpwd123")
    is_admin_or_super_adm = (u_admin["username"] == "admin" or u_admin.get("role") in ["Admin", "Super Admin"])
    can_edit_dob_adm = is_admin_or_super_adm or False
    assert can_edit_dob_adm  # Admin can edit DOB

    # Admin updates DOB: age is recalculated and database is updated
    new_birth_date = datetime.date(1988, 10, 20)
    new_expected_age = max(0, today.year - new_birth_date.year - ((today.month, today.day) < (new_birth_date.month, new_birth_date.day)))
    res_adm = update_user_profile("admindobuser", {
        "dob": new_birth_date.isoformat(),
        "age": new_expected_age
    })
    assert res_adm

    u_admin_after = authenticate_user("admindobuser", "adminpwd123")
    assert u_admin_after["dob"] == "1988-10-20"
    assert u_admin_after["age"] == new_expected_age

    delete_user("dobtestuser")
    delete_user("admindobuser")
    print("✅ Auto-calculate age from DOB and Admin/Super Admin DOB edit permission test passed.")


def test_interactive_db_log_column_safeguards():
    import pandas as pd
    from database import init_db, get_connection
    init_db()
    # Verify source_note column is present in DB table info
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(expenses)")
    cols = [r[1] for r in cursor.fetchall()]
    conn.close()
    assert "source_note" in cols

    # Verify that slice with missing columns does not throw KeyError
    partial_df = pd.DataFrame([{"id": 1, "amount": 100.0, "category": "Food"}])
    desired_cols = ["id", "expense_date", "category", "description", "amount", "financial_year", "quarter", "half_year", "visibility", "username", "family_id", "source_note"]
    safe_cols = [c for c in desired_cols if c in partial_df.columns]
    sliced = partial_df[safe_cols]
    assert list(sliced.columns) == ["id", "category", "amount"]
    print("✅ Interactive database log column safeguards test passed.")


def test_financial_health_report_and_customization():
    import io
    import pandas as pd
    from financial_report import compute_financial_health, generate_html_report, generate_excel_report

    mock_user = {
        "username": "tester",
        "full_name": "Test Investor",
        "age": 36,
        "income_range": "₹10L - ₹25L",
        "risk_tolerance": "Moderate"
    }

    mock_inv = pd.DataFrame([
        {"description": "Nifty 50 ETF", "investment_type": "Equity", "investment_amount": 300000.0, "current_value": 360000.0},
        {"description": "Corporate Bond Fund", "investment_type": "Debt", "investment_amount": 200000.0, "current_value": 215000.0},
        {"description": "Sovereign Gold Bond", "investment_type": "Gold", "investment_amount": 100000.0, "current_value": 130000.0},
    ])

    mock_debts = pd.DataFrame([
        {"debt_name": "Car Loan", "debt_category": "Auto", "outstanding_principal": 150000.0, "interest_rate": 8.5, "monthly_emi": 12000.0, "tenure_months": 15}
    ])

    # 1. Test scoring engine
    res = compute_financial_health(
        user=mock_user,
        inv_df=mock_inv,
        debts_df=mock_debts,
        monthly_income=125000.0,
        monthly_expenses=65000.0,
        liquid_cash=150000.0
    )

    assert 0 <= res["score"] <= 100
    assert res["rating"] in ["Excellent", "Good", "Fair", "Needs Action"]
    assert len(res["pillars"]) == 5
    for p_name, p_data in res["pillars"].items():
        assert p_data["score"] <= p_data["max"]

    m = res["metrics"]
    assert m["tot_portfolio"] == 705000.0
    assert m["tot_debt"] == 150000.0
    assert m["net_worth"] == (705000.0 + 150000.0) - 150000.0  # (Portfolio + Liquid) - Debt
    assert m["savings_rate"] == ((125000.0 - 65000.0) / 125000.0) * 100.0
    assert len(res["strengths"]) > 0

    # 2. Test customizable HTML generation
    custom_opts = {
        "title": "Custom Family Q4 Audit",
        "custom_note": "Targeting 2027 home down payment",
        "sections": ["executive_summary", "net_worth_balance_sheet", "actionable_recommendations"],
        "include_holding_details": False
    }

    html = generate_html_report(mock_user, res, inv_df=mock_inv, debts_df=mock_debts, options=custom_opts)
    assert "Custom Family Q4 Audit" in html
    assert "Targeting 2027 home down payment" in html
    assert "Financial Health Summary" in html
    assert "Net Worth &amp; Wealth Balance Sheet" in html or "Net Worth & Wealth Balance Sheet" in html
    # Sections NOT in custom_opts should not appear
    assert "Debt &amp; Liabilities Audit" not in html and "Debt & Liabilities Audit" not in html

    # 3. Test customizable Excel generation
    excel_bytes = generate_excel_report(mock_user, res, inv_df=mock_inv, debts_df=mock_debts, options=custom_opts)
    assert isinstance(excel_bytes, bytes)
    assert len(excel_bytes) > 200

    try:
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(excel_bytes))
        sheet_names = wb.sheetnames
        assert "Executive Summary" in sheet_names
        assert "Action Plan & Tax" in sheet_names
        assert "Debts & Liabilities" not in sheet_names  # Unselected section excluded
    except ImportError:
        # Fallback text format verified
        assert b"Custom Family Q4 Audit" in excel_bytes

    print("✅ Financial health status & customized report test passed.")


def test_turso_error_fallback_resilience():
    import sqlite3
    import database
    from database import init_db, get_connection, check_turso_connection, enable_turso, disable_turso
    
    # 1. Reset state
    enable_turso()
    database._DB_INITIALIZED = False
    
    # 2. Simulate Turso throwing a LibsqlError during init_db
    class MockFailingLibSqlClient:
        def execute(self, sql, params=()):
            raise Exception("LibsqlError: Server returned HTTP status 503, SERVER_ERROR")
        def close(self):
            pass

    original_get_turso_credentials = database.get_turso_credentials
    original_get_connection = database.get_connection
    try:
        database.get_turso_credentials = lambda: ("libsql://mock-cloud.turso.io", "mocktoken")
        
        def mock_get_conn():
            if database._turso_disabled:
                return original_get_connection()
            return database.LibSQLConnectionWrapper(MockFailingLibSqlClient())
        database.get_connection = mock_get_conn
        
        # Run init_db - must NOT raise, and must fall back to local SQLite cleanly
        init_db(force=True)
        assert database._turso_disabled is True
        assert "503" in database._turso_fallback_reason
        
        # check_turso_connection should report failure with reason
        ok, reason = check_turso_connection()
        assert ok is False
        assert reason is not None
        
        # Subsequent get_connection should return local SQLite connection
        conn = get_connection()
        assert isinstance(conn, sqlite3.Connection)
        conn.close()

        # 3. Verify KeyError('result') resilience: transient retry succeeds on 2nd attempt
        enable_turso()
        class MockTransientKeyErrorClient:
            def __init__(self):
                self.calls = 0
            def execute(self, sql, params=()):
                self.calls += 1
                if self.calls == 1:
                    raise KeyError("result")
                return database.TursoResultSet(("ok",), [(1,)], rows_affected=0)
            def close(self):
                pass

        flaky_client = MockTransientKeyErrorClient()
        w = database.LibSQLConnectionWrapper(flaky_client)
        cur = w.execute("SELECT 1")
        assert cur.fetchone() == (1,)
        assert flaky_client.calls == 2
        assert database._turso_disabled is False

        # 4. Verify persistent KeyError('result') sets clear message (never bare "'result'")
        class MockPermanentKeyErrorClient:
            def execute(self, sql, params=()):
                raise KeyError("result")
            def close(self):
                pass

        bad_wrapper = database.LibSQLConnectionWrapper(MockPermanentKeyErrorClient())
        try:
            bad_wrapper.execute("SELECT 1")
            assert False, "Expected KeyError to propagate after retries"
        except KeyError:
            pass
        assert database._turso_disabled is True
        assert "missing 'result'" in database._turso_fallback_reason

        # 5. Verify TursoQueryError (SQL error) does NOT disable Turso globally
        enable_turso()
        class MockQueryErrorClient:
            def execute(self, sql, params=()):
                raise database.TursoQueryError("SQLITE_UNKNOWN: no such table")
            def close(self):
                pass

        q_wrapper = database.LibSQLConnectionWrapper(MockQueryErrorClient())
        try:
            q_wrapper.execute("SELECT * FROM missing_tbl")
            assert False, "Expected TursoQueryError to propagate"
        except database.TursoQueryError:
            pass
        assert database._turso_disabled is False

        # 6. Verify TursoPipelineClient v2 parsing, error classification, and arg encoding
        p_client = database.TursoPipelineClient("libsql://example-db.turso.io", auth_token="tok")
        assert p_client.pipeline_url == "https://example-db.turso.io/v2/pipeline"
        encoded = [
            database._encode_hrana_arg(None),
            database._encode_hrana_arg(True),
            database._encode_hrana_arg(42),
            database._encode_hrana_arg(3.5),
            database._encode_hrana_arg("hello"),
            database._encode_hrana_arg(b"ab"),
        ]
        assert encoded[0] == {"type": "null"}
        assert encoded[1] == {"type": "integer", "value": "1"}
        assert encoded[2] == {"type": "integer", "value": "42"}
        assert encoded[3] == {"type": "float", "value": 3.5}
        assert encoded[4] == {"type": "text", "value": "hello"}
        assert encoded[5] == {"type": "blob", "base64": "YWI="}

        parsed = database.TursoPipelineClient._parse_step_result({
            "type": "ok",
            "response": {
                "type": "execute",
                "result": {
                    "cols": [{"name": "id"}, {"name": "name"}, {"name": "amt"}, {"name": "note"}],
                    "rows": [[
                        {"type": "integer", "value": "7"},
                        {"type": "text", "value": "Rent"},
                        {"type": "float", "value": 15000.0},
                        {"type": "null"},
                    ]],
                    "affected_row_count": 0,
                    "last_insert_rowid": None,
                },
            },
        })
        assert parsed.columns == ("id", "name", "amt", "note")
        assert parsed.rows == [(7, "Rent", 15000.0, None)]

        # 7. Verify cooldown auto-recovery re-enables Turso once cooldown expires
        database.disable_turso("temporary outage")
        assert database._turso_disabled is True
        database._turso_disabled_until = 0.0  # simulate expired cooldown
        # check_turso_connection should not short-circuit on expired cooldown
        original_cred_fn = database.get_turso_credentials
        database.get_turso_credentials = lambda: (None, None)
        ok_after_cd, reason_after_cd = check_turso_connection()
        assert ok_after_cd is False and reason_after_cd is None
        database.get_turso_credentials = original_cred_fn

    finally:
        database.get_turso_credentials = original_get_turso_credentials
        database.get_connection = original_get_connection
        enable_turso()
        database._DB_INITIALIZED = False
        init_db(force=True)
        
def test_monthly_view_and_transaction_type_handling():
    init_db()
    # 1. Insert both Expense and Income records
    test_records = [
        {"date": "2026-10-01", "category": "Salary", "description": "October Monthly Salary", "amount": 80000.0, "visibility": "Family", "transaction_type": "Income"},
        {"date": "2026-10-05", "category": "Groceries & Provisions", "description": "Supermarket essentials", "amount": 12000.0, "visibility": "Family", "transaction_type": "Expense"},
        {"date": "2026-10-12", "category": "Utilities (Electricity/Water/Gas)", "description": "Electricity Bill", "amount": 3000.0, "visibility": "Family", "transaction_type": "Expense"},
    ]
    inserted = insert_expenses(test_records, source="Monthly Test", username="admin", visibility="Family", family_id=1)
    assert inserted == 3

    # 2. Test get_expenses_df with transaction_type="All"
    df_all = get_expenses_df(username="admin", family_id=1, view_mode="Family", transaction_type="All")
    assert not df_all.empty
    types_found = set(df_all["transaction_type"].unique())
    assert "Income" in types_found and "Expense" in types_found
    assert "Month_Key" in df_all.columns

    # 3. Test get_expenses_df with transaction_type="Income"
    df_income = get_expenses_df(username="admin", family_id=1, view_mode="Family", transaction_type="Income")
    assert not df_income.empty
    assert (df_income["transaction_type"] == "Income").all()
    oct_income_sum = df_income[df_income["expense_date"].dt.strftime("%Y-%m") == "2026-10"]["amount"].sum()
    assert oct_income_sum == 80000.0

    # 4. Test get_expenses_df with transaction_type="Expense"
    df_expense = get_expenses_df(username="admin", family_id=1, view_mode="Family", transaction_type="Expense")
    assert not df_expense.empty
    assert (df_expense["transaction_type"] == "Expense").all()
    oct_exp_sum = df_expense[df_expense["expense_date"].dt.strftime("%Y-%m") == "2026-10"]["amount"].sum()
    assert oct_exp_sum == 15000.0

    # 5. Test Net Savings calculation
    net_savings = oct_income_sum - oct_exp_sum
    assert net_savings == 65000.0
    savings_rate = (net_savings / oct_income_sum) * 100.0
    assert round(savings_rate, 2) == 81.25

    # 6. Test inline editing of transaction_type via update_expenses_df
    target_row = df_expense[df_expense["description"] == "Electricity Bill"].iloc[0]
    update_payload = pd.DataFrame([{
        "id": target_row["id"],
        "expense_date": "2026-10-12",
        "category": "Refund",
        "description": "Electricity Refund",
        "amount": 500.0,
        "visibility": "Family",
        "transaction_type": "Income"
    }])
    upd_cnt = update_expenses_df(update_payload)
    assert upd_cnt == 1

    # Verify that the record is now an Income transaction
    df_recheck = get_expenses_df(username="admin", family_id=1, view_mode="Family", transaction_type="All")
    updated_rec = df_recheck[df_recheck["id"] == target_row["id"]].iloc[0]
    assert updated_rec["transaction_type"] == "Income"
    assert updated_rec["amount"] == 500.0
    assert updated_rec["description"] == "Electricity Refund"

    # 7. Test monthly_view module imports and configuration
    import monthly_view
    assert monthly_view.INCOME_CATEGORIES
    assert "Salary" in monthly_view.INCOME_CATEGORIES
    assert monthly_view.ALL_TRANSACTION_CATEGORIES

    # 8. Test sandbox_get_expenses_df schema completeness (Month_Year, Month_Key, financial_year, etc.)
    from sandbox_data import sandbox_get_expenses_df
    sb_df = sandbox_get_expenses_df(fy="All FYs", username="admin", view_mode="Family", family_id=1)
    assert not sb_df.empty
    for required_col in ["expense_date", "Month_Year", "Month_Key", "Year", "financial_year", "quarter", "half_year", "transaction_type"]:
        assert required_col in sb_df.columns, f"Missing {required_col} in sandbox_get_expenses_df"
    avail_months_sb = sb_df.sort_values("expense_date", ascending=False)["Month_Year"].drop_duplicates().tolist()
    assert len(avail_months_sb) > 0

    # Verify app.py and data_layer.py properly gate sandbox mode behind st.session_state.get("is_sandbox_mode", False)
    with open(os.path.join(os.path.dirname(__file__), "app.py"), "r") as f_app:
        app_src = f_app.read()
    assert 'st.session_state.get("is_sandbox_mode", False)' in app_src
    assert 'get_expenses_df = sandbox_get_expenses_df' not in app_src

    print("✅ Monthly view transaction type handling & net savings test passed.")


def test_mobile_ux_modules_and_reports_engine():
    # 1. Verify all modular pages, UI system, data layer, and report engine import cleanly
    import importlib
    for mod_name in [
        "data_layer",
        "ui",
        "reports_engine",
        "views.home",
        "views.transactions",
        "views.budgets",
        "views.insights",
        "views.reports",
        "views.portfolio",
        "views.loans",
        "views.tax_income",
        "views.retirement",
        "views.academy",
        "views.settings",
        "views.admin",
    ]:
        mod = importlib.import_module(mod_name)
        if mod_name.startswith("views."):
            assert callable(getattr(mod, "render", None)), f"{mod_name} missing render()"

    # 2. Test ui.filter_df_by_month
    import ui
    sample_tx = pd.DataFrame([
        {"expense_date": "2026-11-05", "Month_Key": "2026-11", "category": "Groceries & Provisions", "description": "D-Mart", "amount": 5000.0, "transaction_type": "Expense", "visibility": "Family"},
        {"expense_date": "2026-11-01", "Month_Key": "2026-11", "category": "Salary", "description": "Nov Salary", "amount": 100000.0, "transaction_type": "Income", "visibility": "Family"},
        {"expense_date": "2026-10-10", "Month_Key": "2026-10", "category": "Rent & Housing", "description": "Oct Rent", "amount": 25000.0, "transaction_type": "Expense", "visibility": "Family"},
    ])
    assert len(ui.filter_df_by_month(sample_tx, "All Months")) == 3
    nov_df = ui.filter_df_by_month(sample_tx, "2026-11")
    assert len(nov_df) == 2

    # 3. Test reports_engine Monthly Statement, FY Summary, Portfolio Statement, Tax Summary
    import reports_engine
    m_data = reports_engine.build_monthly_statement_data(nov_df, "2026-11", recurring_monthly_income=0.0)
    assert m_data["total_income"] == 100000.0
    assert m_data["tx_expense"] == 5000.0
    assert m_data["net_savings"] == 95000.0
    m_html = reports_engine.generate_monthly_statement_html(m_data, user_label="Admin")
    assert "Monthly Statement" in m_html and "D-Mart" in m_html
    m_xlsx = reports_engine.generate_monthly_statement_excel(m_data)
    assert isinstance(m_xlsx, bytes) and len(m_xlsx) > 200

    fy_data = reports_engine.build_fy_summary_data(sample_tx, "FY 2026-27")
    assert fy_data["total_expense"] == 30000.0
    fy_html = reports_engine.generate_fy_summary_html(fy_data, user_label="Admin")
    assert "FY 2026-27" in fy_html
    fy_xlsx = reports_engine.generate_fy_summary_excel(fy_data)
    assert isinstance(fy_xlsx, bytes) and len(fy_xlsx) > 200

    inv_sample = pd.DataFrame([
        {"description": "NIFTYBEES", "resolved_name": "Nippon Nifty ETF", "platform": "Zerodha", "investment_type": "Equity", "investment_amount": 100000.0, "current_value": 120000.0, "returns_pct": 20.0}
    ])
    p_html = reports_engine.generate_portfolio_statement_html(inv_sample, user_label="Admin")
    assert "Portfolio Statement" in p_html and "Nippon Nifty ETF" in p_html
    p_xlsx = reports_engine.generate_portfolio_statement_excel(inv_sample)
    assert isinstance(p_xlsx, bytes) and len(p_xlsx) > 200

    t_html = reports_engine.generate_tax_summary_html(
        {"gross_slab_income": 1200000.0, "total_deduction": 75000.0, "taxable_income": 1125000.0, "total_tax": 65000.0, "balance_due": 5000.0, "income_breakdown": [{"source": "Salary", "annual": 1200000.0}]},
        fy="FY 2025-26", regime="New Regime", user_label="Admin",
    )
    assert "Tax Summary" in t_html and "Salary" in t_html

    debt_sample = pd.DataFrame([
        {"loan_name": "Home Loan", "loan_type": "Home Loan", "outstanding_principal": 4500000.0, "interest_rate": 8.5, "emi_amount": 42000.0, "remaining_months": 180}
    ])
    d_html = reports_engine.generate_debt_schedule_html(debt_sample, user_label="Admin")
    assert "Debt &amp; Amortization Schedule" in d_html and "Home Loan" in d_html
    d_xlsx = reports_engine.generate_debt_schedule_excel(debt_sample)
    assert isinstance(d_xlsx, bytes) and len(d_xlsx) > 200

    # 4. Verify sandbox_get_user_investments_df matches real database schema
    from sandbox_data import sandbox_get_user_investments_df
    sb_inv = sandbox_get_user_investments_df("admin", family_id=1)
    for col in ["investment_type", "platform", "investment_amount", "current_value", "returns_pct", "unrealized_gain", "description", "resolved_name", "market_cap", "sector_segment"]:
        assert col in sb_inv.columns, f"Missing {col} in sandbox_get_user_investments_df"

    print("✅ Mobile-first UX modules & shared reports engine test passed.")


def test_onboarding_state_and_navigation_guides():
    import onboarding
    from database import authenticate_user, create_user, update_user_onboarding_state

    # 1. Verify onboarding flags migrate & persist via authenticate_user
    init_db()
    create_user("onboard_tester", "pass1234", "Onboard Tester", role="Member", family_id=1)
    u = authenticate_user("onboard_tester", "pass1234")
    assert u is not None
    assert "onboarding_completed" in u and "onboarding_checklist_dismissed" in u
    assert u["onboarding_completed"] == 0 and u["onboarding_checklist_dismissed"] == 0

    assert update_user_onboarding_state("onboard_tester", tour_completed=True, checklist_dismissed=True) is True
    u_after = authenticate_user("onboard_tester", "pass1234")
    assert u_after["onboarding_completed"] == 1
    assert u_after["onboarding_checklist_dismissed"] == 1

    assert update_user_onboarding_state("onboard_tester", tour_completed=False, checklist_dismissed=False) is True
    u_reset = authenticate_user("onboard_tester", "pass1234")
    assert u_reset["onboarding_completed"] == 0
    assert u_reset["onboarding_checklist_dismissed"] == 0

    # 2. Verify all 12 pages have complete contextual help metadata
    expected_pages = {
        "home", "transactions", "budgets", "insights", "reports",
        "portfolio", "loans", "tax", "retirement", "academy", "settings", "admin",
    }
    assert expected_pages.issubset(set(onboarding.PAGE_HELP_GUIDES.keys()))
    for pkey in expected_pages:
        g = onboarding.PAGE_HELP_GUIDES[pkey]
        assert g.get("title") and g.get("summary") and len(g.get("sections", [])) >= 2

    # 3. Verify searchable intent directory
    assert len(onboarding.filter_intent_directory("")) == len(onboarding.INTENT_DIRECTORY)
    pdf_hits = onboarding.filter_intent_directory("hdfc pdf")
    assert any(h["page"] == "transactions" and h["sub_tab"] == "📤 Import" for h in pdf_hits)
    tax_hits = onboarding.filter_intent_directory("80c tax")
    assert any(h["page"] == "tax" for h in tax_hits)
    assert onboarding.filter_intent_directory("zzzz_no_match_xyz") == []
    for entry in onboarding.INTENT_DIRECTORY:
        assert entry["page"] in expected_pages

    # 4. Verify live Getting Started checklist progress math (0/5, partial, 5/5)
    empty_status = onboarding.compute_checklist_steps(
        current_user={"username": "newuser", "dob": ""},
        all_tx_df=pd.DataFrame(),
        income_df=pd.DataFrame(),
        budget_df=pd.DataFrame(),
        inv_df=pd.DataFrame(),
        debts_df=pd.DataFrame(),
        report_generated=False,
    )
    assert empty_status["completed"] == 0 and empty_status["total"] == 5 and empty_status["pct"] == 0
    assert empty_status["all_done"] is False and empty_status["next_step_id"] == "income"

    partial_status = onboarding.compute_checklist_steps(
        current_user={"username": "newuser", "dob": ""},
        all_tx_df=pd.DataFrame([{"transaction_type": "Income", "amount": 50000.0}]),
        income_df=pd.DataFrame(),
        budget_df=pd.DataFrame(),
        inv_df=pd.DataFrame(),
        debts_df=pd.DataFrame(),
    )
    assert partial_status["completed"] == 2 and partial_status["pct"] == 40
    assert partial_status["next_step_id"] == "budget"

    full_status = onboarding.compute_checklist_steps(
        current_user={"username": "newuser", "dob": "1990-01-01"},
        all_tx_df=pd.DataFrame([{"transaction_type": "Expense", "amount": 1000.0}]),
        income_df=pd.DataFrame([{"monthly_equivalent": 100000.0}]),
        budget_df=pd.DataFrame([{"category": "Rent", "Annual_Budget": 300000.0}]),
        inv_df=pd.DataFrame([{"current_value": 50000.0}]),
        debts_df=pd.DataFrame(),
        report_generated=True,
    )
    assert full_status["completed"] == 5 and full_status["pct"] == 100 and full_status["all_done"] is True
    assert full_status["next_step_id"] is None

    print("✅ First-time onboarding state, checklist & navigation guides test passed.")


def test_email_investment_sync_and_reconciliation():
    import imap_sync
    import reconciliation_engine
    from database import (
        apply_reconciled_investments,
        clear_email_sync_log,
        get_last_email_sync_info,
        get_processed_email_ids,
        log_synced_emails,
        update_user_profile,
        authenticate_user,
        create_user,
    )

    init_db()

    # 1. Email header classification (BSE, NSE, AMCs, RTAs, bonds, brokers, expenses, promo spam)
    assert imap_sync.classify_financial_email("donotreply@camsonline.com", "Consolidated Account Statement (CAS) - Oct 2026") == "investment"
    assert imap_sync.classify_financial_email("alerts@zerodha.com", "Daily Contract Note for Equity Trades") == "investment"
    assert imap_sync.classify_financial_email("noreply@groww.in", "SIP Allotment Confirmation - Parag Parikh Flexi Cap") == "investment"
    assert imap_sync.classify_financial_email("investor@itc.in", "Dividend Credit Advice for FY 2025-26") == "investment"
    assert imap_sync.classify_financial_email("alerts@nseindia.com", "NSE Daily Trade Alert - Trades Executed on 26-Nov-2026") == "investment"
    assert imap_sync.classify_financial_email("bsealert@bseindia.com", "Funds and Securities Balance Statement - BSE") == "investment"
    assert imap_sync.classify_financial_email("bsestar@bseindia.com", "BSE StAR MF Order Confirmation - Purchase") == "investment"
    assert imap_sync.classify_financial_email("care@adityabirlacapital.com", "Statement of Account - Folio 1029384") == "investment"
    assert imap_sync.classify_financial_email("noreply@quantmutual.com", "Units Allotted - Quant Small Cap Fund") == "investment"
    assert imap_sync.classify_financial_email("rnt.helpdesk@linkintime.co.in", "Interim Dividend Payment Intimation") == "investment"
    assert imap_sync.classify_financial_email("noreply@rbiretaildirect.org.in", "Sovereign Gold Bond (SGB) Allotment Confirmation") == "investment"
    assert imap_sync.classify_financial_email("support@wintwealth.com", "Bond Coupon Payment Credited") == "investment"
    assert imap_sync.classify_financial_email("alerts@hdfcbank.net", "Rs. 2,450 debited via UPI") == "expense"
    assert imap_sync.classify_financial_email("offers@hdfcbank.net", "Pre-approved instant loan offer expires tonight!") is None
    assert imap_sync.classify_financial_email("marketing@sbimf.com", "NFO Open - Invest Now in our New Thematic Fund!") is None

    # 2. HTML-only email extraction
    html_sample = "<html><style>.x{color:red}</style><body><p>SIP Allotted</p><table><tr><td>Fund</td><td>₹10,000</td></tr></table></body></html>"
    extracted = imap_sync.extract_text_from_html(html_sample)
    assert "SIP Allotted" in extracted and "10,000" in extracted and ".x{color:red}" not in extracted

    # 3. IMAP configuration gate
    assert imap_sync.is_imap_configured({"imap_email": "", "imap_app_password": ""}) is False
    assert imap_sync.is_imap_configured({"imap_email": "u@gmail.com", "imap_app_password": ""}) is False
    assert imap_sync.is_imap_configured({"imap_email": "u@gmail.com", "imap_app_password": "abcd efgh ijkl mnop"}) is True

    # 4. Investment reconciliation (ISIN match, fuzzy match, drift policy toggle, new holding, dividend, CAS audit)
    existing_inv = pd.DataFrame([
        {
            "id": 101,
            "platform": "Groww",
            "investment_type": "Mutual Funds",
            "investment_amount": 100000.0,
            "current_value": 115000.0,
            "units": 140.0,
            "avg_buy_price": 714.28,
            "description": "PPFAS Flexi Cap",
            "resolved_name": "Parag Parikh Flexi Cap Fund",
            "isin": "INF879O01027",
            "folio_number": "1234567",
            "stop_loss_pct": -12.0,
            "target_profit_pct": 35.0,
        },
        {
            "id": 102,
            "platform": "Zerodha",
            "investment_type": "Equity",
            "investment_amount": 50000.0,
            "current_value": 55000.0,
            "units": 50.0,
            "avg_buy_price": 1000.0,
            "description": "HDFCBANK",
            "resolved_name": "HDFC Bank Ltd",
            "isin": "INE040A01034",
            "folio_number": "",
            "stop_loss_pct": -10.0,
            "target_profit_pct": 25.0,
        },
        {
            "id": 103,
            "platform": "Groww",
            "investment_type": "Mutual Funds",
            "investment_amount": 30000.0,
            "current_value": 34000.0,
            "units": 100.0,
            "avg_buy_price": 300.0,
            "description": "Axis Bluechip Fund",
            "resolved_name": "Axis Bluechip Fund Direct Growth",
            "isin": "INF846K01DP8",
            "folio_number": "999888",
            "stop_loss_pct": 0.0,
            "target_profit_pct": 0.0,
        },
    ])
    existing_exp = pd.DataFrame([
        {
            "id": 501,
            "expense_date": "2026-11-10",
            "category": "Groceries & Provisions",
            "description": "BigBasket Order",
            "amount": 1850.0,
            "transaction_type": "Expense",
        }
    ])

    extracted_inv = [
        # Drifted holding matched by ISIN
        {"name_or_symbol": "Parag Parikh Flexi Cap Direct Plan Growth", "type": "Mutual Funds", "platform": "CAMS", "record_kind": "snapshot", "action": "HOLD", "isin": "INF879O01027", "units": 155.0, "amount": 110000.0, "current_value": 128000.0},
        # Exact matched holding (no drift)
        {"name_or_symbol": "HDFC Bank", "type": "Equity", "platform": "NSDL", "record_kind": "snapshot", "action": "HOLD", "isin": "INE040A01034", "units": 50.0, "amount": 50000.0, "current_value": 55200.0},
        # Brand new holding
        {"name_or_symbol": "HDFC Mid-Cap Opportunities Fund", "type": "Mutual Funds", "platform": "CAMS", "record_kind": "snapshot", "action": "HOLD", "isin": "INF179K01XQ0", "units": 84.2, "amount": 15000.0, "current_value": 15800.0},
        # SIP trade confirmation (for cross-check with bank debit)
        {"name_or_symbol": "Nifty 50 Index Fund", "type": "Mutual Funds", "platform": "Coin", "record_kind": "trade", "action": "SIP", "trade_date": "2026-11-15", "units": 40.0, "amount": 10000.0, "current_value": 10000.0},
        # Dividend credit
        {"name_or_symbol": "ITC Ltd", "type": "Equity", "platform": "NSDL", "record_kind": "dividend", "action": "DIVIDEND", "trade_date": "2026-11-12", "amount": 1450.0},
    ]

    rec_upd = reconciliation_engine.reconcile_investments(
        extracted_inv, existing_inv, existing_exp, update_existing_default=True
    )
    assert rec_upd["summary"]["drift"] == 1
    assert rec_upd["summary"]["matched"] == 1
    assert rec_upd["summary"]["new"] == 2
    assert rec_upd["summary"]["dividends"] == 1
    # Axis Bluechip missing from 3-holding CAS snapshot should generate a non-destructive audit alert
    assert any(a["kind"] == "missing_in_snapshot" for a in rec_upd["audit_alerts"])
    ppfas_row = next(r for r in rec_upd["rows"] if r["matched_id"] == 101)
    assert ppfas_row["action"] == "Update Existing"

    # When user chooses Add-New-Only policy, drifted holding defaults to Skip (Keep Manual)
    rec_manual = reconciliation_engine.reconcile_investments(
        extracted_inv, existing_inv, existing_exp, update_existing_default=False
    )
    ppfas_manual = next(r for r in rec_manual["rows"] if r["matched_id"] == 101)
    assert ppfas_manual["action"] == "Skip (Keep Manual)"

    # 4b. Exchange (NSE/BSE) + Broker duplicate trade deduplication & cross-verification
    exch_and_broker = [
        {"name_or_symbol": "TCS", "type": "Equity", "platform": "NSE", "record_kind": "trade", "action": "BUY", "trade_date": "2026-11-20", "units": 5.0, "amount": 20000.0, "current_value": 20000.0, "_source_email": "NSE Daily Trade Alert"},
        {"name_or_symbol": "TCS Ltd", "type": "Equity", "platform": "Zerodha", "record_kind": "trade", "action": "BUY", "trade_date": "2026-11-20", "units": 5.0, "amount": 20000.0, "current_value": 20000.0, "isin": "INE467B01029", "_source_email": "Zerodha Contract Note"},
    ]
    rec_xver = reconciliation_engine.reconcile_investments(exch_and_broker, existing_inv, existing_exp)
    assert len(rec_xver["rows"]) == 1
    assert rec_xver["rows"][0]["platform"] == "Zerodha"
    assert rec_xver["rows"][0]["isin"] == "INE467B01029"
    assert "Verified by NSE" in rec_xver["rows"][0]["match_reason"]

    # 5. Expense reconciliation + SIP debit logged under Insurance & Investments with explicit tag suggestion
    extracted_exp = pd.DataFrame([
        {"date": "2026-11-10", "description": "BigBasket", "amount": 1850.0, "transaction_type": "Expense", "category": "Groceries & Provisions"},
        {"date": "2026-11-15", "description": "ACH Debit ICCL Coin SIP", "amount": 10000.0, "transaction_type": "Expense", "category": "Miscellaneous"},
        {"date": "2026-11-18", "description": "Swiggy Dinner", "amount": 650.0, "transaction_type": "Expense", "category": "Dining & Swiggy/Zomato"},
    ])
    rec_exp = reconciliation_engine.reconcile_expenses(
        extracted_exp, existing_exp, investment_items=extracted_inv, existing_inv_df=existing_inv
    )
    assert len(rec_exp) == 3
    bb_row = rec_exp[rec_exp["description"] == "BigBasket"].iloc[0]
    assert bb_row["import"] == False and bb_row["status"].startswith("🟢")
    sip_row = rec_exp[rec_exp["description"].str.contains("Coin SIP")].iloc[0]
    assert sip_row["import"] == True
    assert sip_row["category"] == "Insurance & Investments"
    assert "Nifty 50 Index Fund" in sip_row["suggested_tag"]
    assert "Insurance & Investments" in sip_row["suggested_tag"]

    # 6. DB persistence: cas_pdf_password, email_sync_log, apply_reconciled_investments preserving alerts
    create_user("sync_tester", "pass1234", "Sync Tester", role="Member", family_id=1)
    assert update_user_profile("sync_tester", {"cas_pdf_password": "ABCDE1234F"}) is True
    u_sync = authenticate_user("sync_tester", "pass1234")
    assert u_sync["cas_pdf_password"] == "ABCDE1234F"

    assert log_synced_emails("sync_tester", 1, [{"message_id": "<msg-1@cams>", "subject": "CAS", "email_kind": "investment", "items_extracted": 3}]) == 1
    assert "<msg-1@cams>" in get_processed_email_ids("sync_tester")
    assert get_last_email_sync_info("sync_tester")["total_emails"] == 1
    assert clear_email_sync_log("sync_tester") == 1
    assert get_processed_email_ids("sync_tester") == set()

    # Insert an initial holding with stop-loss/target alerts, then reconcile update and verify alerts preserved
    from database import batch_insert_investments, get_user_investments_df
    batch_insert_investments([{
        "name_or_symbol": "Parag Parikh Flexi Cap",
        "type": "Mutual Funds",
        "platform": "Groww",
        "amount": 100000.0,
        "current_value": 115000.0,
        "units": 140.0,
        "avg_buy_price": 714.28,
        "stop_loss_pct": -12.5,
        "target_profit_pct": 40.0,
        "isin": "INF879O01027",
    }], username="sync_tester", family_id=1)
    inv_before = get_user_investments_df(username="sync_tester", family_id=1)
    orig_id = int(inv_before.iloc[0]["id"])

    res_apply = apply_reconciled_investments([
        {
            "operation": "update",
            "matched_id": orig_id,
            "units": 155.0,
            "amount": 110000.0,
            "current_value": 128000.0,
            "avg_buy_price": 709.68,
            "isin": "INF879O01027",
            "folio_number": "1234567",
        },
        {
            "operation": "insert",
            "name_or_symbol": "HDFC Mid-Cap Opp",
            "type": "Mutual Funds",
            "platform": "CAMS",
            "units": 84.2,
            "amount": 15000.0,
            "current_value": 15800.0,
            "isin": "INF179K01XQ0",
        },
    ], username="sync_tester", family_id=1)
    assert res_apply["updated"] == 1 and res_apply["inserted"] == 1

    inv_after = get_user_investments_df(username="sync_tester", family_id=1)
    assert len(inv_after) == 2
    upd_rec = inv_after[inv_after["id"] == orig_id].iloc[0]
    assert float(upd_rec["units"]) == 155.0
    assert float(upd_rec["current_value"]) == 128000.0
    # Stop-loss & target alerts strictly preserved!
    assert float(upd_rec["stop_loss_pct"]) == -12.5
    assert float(upd_rec["target_profit_pct"]) == 40.0

    print("✅ Smart email investment sync, cross-validation & reconciliation test passed.")


def test_auto_pdf_password_resolver():
    import io
    import pdf_password_resolver
    from database import (
        authenticate_user,
        clear_pdf_password_patterns,
        create_user,
        get_pdf_pattern_count,
        get_sender_pdf_formula,
        update_user_profile,
    )

    init_db()
    create_user("pdf_tester", "pass1234", "Mr. Rovin Pulikken", role="Member", family_id=1)
    assert update_user_profile("pdf_tester", {
        "dob": "1990-08-15",
        "pan_number": "ABCDE1234F",
        "mobile_last4": "9876",
    }) is True
    u = authenticate_user("pdf_tester", "pass1234")
    assert u["pan_number"] == "ABCDE1234F" and u["mobile_last4"] == "9876"

    try:
        import pypdf
        has_pypdf = True
    except ImportError:
        has_pypdf = False

    orig_is_enc = pdf_password_resolver.is_pdf_encrypted
    orig_try_dec = pdf_password_resolver._try_decrypt_with_password

    def _make_encrypted_pdf(pwd: str) -> bytes:
        if has_pypdf:
            w = pypdf.PdfWriter()
            w.add_blank_page(width=200, height=200)
            w.encrypt(pwd)
            buf = io.BytesIO()
            w.write(buf)
            return buf.getvalue()
        return f"MOCK_ENC::{pwd}".encode("utf-8")

    if not has_pypdf:
        pdf_password_resolver.is_pdf_encrypted = lambda b: b.startswith(b"MOCK_ENC::")
        pdf_password_resolver._try_decrypt_with_password = (
            lambda b, p: b"MOCK_DEC_PDF" if b == f"MOCK_ENC::{p}".encode("utf-8") else None
        )

    try:
        cases = [
            (
                "ROVI1508",
                "alerts@hdfcbank.net",
                "Your statement PDF is password protected. Password is the first 4 letters of your name in UPPERCASE followed by DDMM of your Date of Birth.",
                "HDFC_Nov.pdf",
            ),
            (
                "rovi1508",
                "estatement@icicibank.com",
                "To open the PDF, enter first 4 letters of your name in lowercase followed by DDMM of DOB.",
                "ICICI_Nov.pdf",
            ),
            (
                "ABCDE1234F",
                "ecas@nsdl.co.in",
                "Your NSDL Consolidated Account Statement password is your 10-character PAN in CAPITAL letters.",
                "NSDL_CAS.pdf",
            ),
            (
                "15081990",
                "statements@sbi.co.in",
                "Password to open this statement is your Date of Birth in DDMMYYYY format.",
                "SBI_Stmt.pdf",
            ),
            (
                "ROVI9876",
                "alerts@axisbank.com",
                "Password is combination of first 4 letters of your name in CAPS and last 4 digits of your registered mobile number.",
                "Axis_Card.pdf",
            ),
            (
                "10293847",
                "care@sbimf.com",
                "Dear Investor, Folio No: 10293847. Password to open the attached PDF is your Folio Number.",
                "SBIMF_SOA.pdf",
            ),
        ]

        for pwd, sender, body, fname in cases:
            enc = _make_encrypted_pdf(pwd)
            assert pdf_password_resolver.is_pdf_encrypted(enc) is True
            dec, meta = pdf_password_resolver.resolve_and_decrypt_pdf(
                enc, email_body=body, sender=sender, user_dict=u, filename=fname
            )
            assert dec is not None, f"Failed to auto-unlock {fname} ({pwd}): {meta}"
            assert meta["unlocked"] is True and meta["was_encrypted"] is True
            assert pdf_password_resolver.is_pdf_encrypted(dec) is False

        # Verify learned sender formula hits Stage 0 ('learned_pattern') on repeat email without even needing hint text!
        assert get_sender_pdf_formula("pdf_tester", "hdfcbank.net") == "FIRST4_UPPER+DOB_DDMM"
        assert get_pdf_pattern_count("pdf_tester") >= 4
        enc_hdfc2 = _make_encrypted_pdf("ROVI1508")
        dec2, meta2 = pdf_password_resolver.resolve_and_decrypt_pdf(
            enc_hdfc2, email_body="", sender="alerts@hdfcbank.net", user_dict=u, filename="HDFC_Dec.pdf"
        )
        assert dec2 is not None and meta2["stage"] == "learned_pattern"

        # Verify unknown custom password fails cleanly and preserves the extracted email hint
        enc_custom = _make_encrypted_pdf("MY_SECRET_CUSTOM_99")
        dec_bad, meta_bad = pdf_password_resolver.resolve_and_decrypt_pdf(
            enc_custom,
            email_body="To open the attached PDF, enter your custom CAMS CAS password.",
            sender="donotreply@camsonline.com",
            user_dict=u,
            filename="CAMS_Custom.pdf",
        )
        assert dec_bad is None and meta_bad["unlocked"] is False
        assert "custom cams cas password" in meta_bad["hint"].lower()

        assert clear_pdf_password_patterns("pdf_tester") >= 4
        assert get_pdf_pattern_count("pdf_tester") == 0
    finally:
        pdf_password_resolver.is_pdf_encrypted = orig_is_enc
        pdf_password_resolver._try_decrypt_with_password = orig_try_dec

    print("✅ 100% local auto PDF password resolver & learned pattern test passed.")


def test_closed_beta_readiness():
    import crypto_utils
    import data_layer
    from database import (
        authenticate_user,
        create_user,
        delete_user_account_and_data,
        get_all_beta_feedback,
        get_beta_usage_summary,
        get_beta_user_count,
        get_connection,
        get_daily_ai_usage,
        log_usage_event,
        record_ai_usage,
        submit_beta_feedback,
        update_user_profile,
    )

    init_db()

    # 1. Fernet encryption at rest + legacy plaintext passthrough
    raw_pan = "ABCDE1234F"
    enc_pan = crypto_utils.encrypt_secret(raw_pan)
    assert enc_pan.startswith("enc::") and raw_pan not in enc_pan
    assert crypto_utils.decrypt_secret(enc_pan) == raw_pan
    assert crypto_utils.decrypt_secret("LEGACY_PLAIN_VALUE") == "LEGACY_PLAIN_VALUE"
    assert crypto_utils.encrypt_secret("") == ""

    # 2. Verify DB stores sensitive user fields encrypted and authenticates back decrypted
    create_user("beta_alice", "pass1234", "Alice Beta", role="Member", family_id=1)
    assert update_user_profile("beta_alice", {
        "pan_number": "XYZAB9876K",
        "imap_app_password": "abcd efgh ijkl mnop",
        "pdf_password": "ALIC0101",
        "cas_pdf_password": "XYZAB9876K",
    }) is True
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT pan_number, imap_app_password, pdf_password FROM users WHERE username = 'beta_alice'")
    raw_row = cur.fetchone()
    conn.close()
    assert str(raw_row[0]).startswith("enc::") and "XYZAB9876K" not in str(raw_row[0])
    assert str(raw_row[1]).startswith("enc::")
    assert str(raw_row[2]).startswith("enc::")

    u_alice = authenticate_user("beta_alice", "pass1234")
    assert u_alice["pan_number"] == "XYZAB9876K"
    assert u_alice["imap_app_password"] == "abcd efgh ijkl mnop"
    assert u_alice["pdf_password"] == "ALIC0101"

    # 3. Beta user seat counter (excludes built-in 'admin')
    assert get_beta_user_count() >= 1
    cfg = data_layer.get_beta_config()
    assert cfg["max_users"] == 200 and cfg["daily_ai_limit"] == 20

    # 4. Daily platform AI quota enforcement
    assert get_daily_ai_usage("beta_alice") == 0
    assert record_ai_usage("beta_alice", "email_sync") == 1
    assert record_ai_usage("beta_alice", "statement_import") == 2
    assert get_daily_ai_usage("beta_alice") == 2

    # 5. Beta feedback & telemetry summary
    assert submit_beta_feedback("beta_alice", 1, "portfolio", 5, "Email / PDF Sync", "CAMS PDF auto-unlocked cleanly!") is True
    fb_df = get_all_beta_feedback()
    assert not fb_df.empty and "CAMS PDF auto-unlocked cleanly!" in fb_df["message"].tolist()

    log_usage_event("beta_alice", 1, "view:portfolio", page_name="portfolio")
    log_usage_event("beta_alice", 1, "email_sync", page_name="portfolio")
    summary = get_beta_usage_summary()
    assert summary["beta_users"] >= 1
    assert summary["active_7d"] >= 1
    assert summary["feedback_count"] >= 1 and summary["avg_rating"] > 0

    # 6. Permanent self-delete account & cascade erasure (admin protected)
    ok_adm, _, _ = delete_user_account_and_data("admin")
    assert ok_adm is False

    insert_expenses(
        [{"date": "2026-11-20", "category": "Groceries & Provisions", "description": "Alice test", "amount": 500.0, "visibility": "Private", "transaction_type": "Expense"}],
        source="Test", username="beta_alice", visibility="Private", family_id=1,
    )
    ok_del, _, counts = delete_user_account_and_data("beta_alice")
    assert ok_del is True
    assert counts["users"] == 1
    assert counts["expenses"] >= 1
    assert counts["ai_usage_log"] >= 2
    assert authenticate_user("beta_alice", "pass1234") is None

    print("✅ Closed-beta readiness (encryption, seat cap, AI quota, feedback, telemetry, erasure) test passed.")


def test_biometric_oidc_auth_and_linking():
    import biometric_auth
    from database import (
        authenticate_user,
        create_oidc_family,
        create_user,
        get_user_by_oidc_sub_or_email,
        join_oidc_family_by_code,
        link_user_oidc,
        unlink_user_oidc,
        update_user_profile,
    )

    init_db()

    # 1. Pure parser tests for [auth] Secrets shapes
    assert biometric_auth.parse_oidc_providers_from_auth_dict({}) == []
    assert biometric_auth.parse_oidc_providers_from_auth_dict({"redirect_uri": "https://x.app/oauth2callback"}) == []

    # Named Auth0 + Google providers
    provs = biometric_auth.parse_oidc_providers_from_auth_dict({
        "redirect_uri": "https://fincompass.streamlit.app/oauth2callback",
        "cookie_secret": "super-secret-cookie",
        "auth0": {
            "client_id": "a0_id",
            "client_secret": "a0_sec",
            "server_metadata_url": "https://my-tenant.auth0.com/.well-known/openid-configuration",
        },
        "google": {
            "client_id": "g_id",
            "client_secret": "g_sec",
            "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration",
        },
    })
    assert len(provs) == 2
    assert provs[0]["key"] == "auth0" and "Biometrics / Passkey" in provs[0]["label"]
    assert provs[1]["key"] == "google" and "Google" in provs[1]["label"]

    # Unnamed single default [auth] provider
    default_provs = biometric_auth.parse_oidc_providers_from_auth_dict({
        "redirect_uri": "https://fincompass.streamlit.app/oauth2callback",
        "cookie_secret": "super-secret-cookie",
        "client_id": "single_id",
        "client_secret": "single_sec",
        "server_metadata_url": "https://my-tenant.auth0.com/.well-known/openid-configuration",
    })
    assert len(default_provs) == 1 and default_provs[0]["key"] is None

    # Safe wrapper outside ScriptRunContext must never crash
    assert biometric_auth.get_oidc_identity() is None

    # 2. Auto-link existing password user by verified email & decrypt encrypted fields
    create_user("bio_existing", "pass1234", "Priya Bio", role="Member", family_id=1)
    assert update_user_profile("bio_existing", {
        "email": "priya.bio@example.com",
        "pan_number": "PQRSD5678M",
    }) is True

    matched = get_user_by_oidc_sub_or_email(
        "auth0|passkey-priya-001", email="PRIYA.BIO@EXAMPLE.COM", provider="auth0"
    )
    assert matched is not None
    assert matched["username"] == "bio_existing"
    assert matched["oidc_sub"] == "auth0|passkey-priya-001"
    assert matched["oidc_provider"] == "auth0"
    assert matched["pan_number"] == "PQRSD5678M"

    # Subsequent login by sub alone (even without email) finds the same user
    matched_sub = get_user_by_oidc_sub_or_email("auth0|passkey-priya-001")
    assert matched_sub is not None and matched_sub["username"] == "bio_existing"

    # Unlinking clears oidc_sub so sub lookup no longer matches
    assert unlink_user_oidc("bio_existing") is True
    assert get_user_by_oidc_sub_or_email("auth0|passkey-priya-001") is None
    # Re-link manually
    assert link_user_oidc("bio_existing", "auth0|passkey-priya-001", "auth0") is True
    assert get_user_by_oidc_sub_or_email("auth0|passkey-priya-001")["username"] == "bio_existing"

    # 3. Provision a brand-new OIDC household (Create Family)
    ok_fam, msg_fam, fam_user = create_oidc_family(
        family_name="Mehta Passkey Family",
        username="aarav_mehta",
        full_name="Aarav Mehta",
        email="aarav.mehta@example.com",
        oidc_sub="auth0|aarav-001",
        provider="auth0",
    )
    assert ok_fam is True, msg_fam
    assert fam_user is not None and fam_user["role"] == "Admin"
    assert fam_user["oidc_sub"] == "auth0|aarav-001"
    fam_code = fam_user["family_code"]
    assert fam_code

    # 4. Provision a second OIDC user joining that household by invite code
    ok_join, msg_join, join_user = join_oidc_family_by_code(
        family_code=fam_code,
        username="diya_mehta",
        full_name="Diya Mehta",
        email="diya.mehta@example.com",
        oidc_sub="google-oauth2|diya-002",
        provider="google",
    )
    assert ok_join is True, msg_join
    assert join_user is not None and join_user["family_id"] == fam_user["family_id"]
    assert join_user["role"] == "Member"

    # Invalid family code cleanly rejected
    ok_bad, _, bad_user = join_oidc_family_by_code(
        family_code="INVALID-CODE-999",
        username="nobody_user",
        full_name="Nobody",
        email="nobody@example.com",
        oidc_sub="auth0|nobody-999",
        provider="auth0",
    )
    assert ok_bad is False and bad_user is None

    print("✅ Biometric / Passkey OIDC login, auto-linking & household provisioning test passed.")


def test_indian_dmy_date_parsing_and_transactions():
    import io
    import datetime as _dt
    from config import parse_indian_date, normalize_indian_date_str
    import reconciliation_engine
    from views.transactions import _import_from_excel_or_csv
    from database import insert_expenses, get_expenses_df, update_expenses_df

    init_db()

    # 1. Exact regression case: Oct 12 2026 must NEVER flip to Dec 10 2026
    expected = _dt.date(2026, 10, 12)
    for sample in (
        "12/10/2026",
        "12-10-2026",
        "12.10.2026",
        "12/10/26",
        "12-10-26",
        "2026-10-12",
        "2026/10/12",
        "2026-10-12 09:30:00",
        "12 Oct 2026",
        "12-Oct-2026",
        "12th Oct 2026",
        "Oct 12, 2026",
        "12 October 2026",
    ):
        got = parse_indian_date(sample)
        assert got == expected, f"Failed on {sample!r}: expected {expected}, got {got}"
        assert normalize_indian_date_str(sample) == "2026-10-12"

    # Unambiguous US fallback when day > 12 in second slot (e.g. 10/25/2026)
    assert parse_indian_date("10/25/2026") == _dt.date(2026, 10, 25)
    assert parse_indian_date("25/10/2026") == _dt.date(2026, 10, 25)
    assert parse_indian_date("") is None

    # 2. reconciliation_engine._safe_date uses DD/MM/YYYY
    assert reconciliation_engine._safe_date("12/10/2026") == expected
    assert reconciliation_engine._safe_date("2026-10-12") == expected

    # 3. CSV upload with Indian DD/MM/YYYY dates parses 12/10/2026 as Oct 12 2026
    class _FakeCSV(io.BytesIO):
        def __init__(self, content: bytes, name: str):
            super().__init__(content)
            self.name = name

    csv_bytes = b"Date,Description,Amount,Category\n12/10/2026,Swiggy Lunch,650,Dining & Swiggy/Zomato\n05-10-2026,DMart,2400,Groceries & Provisions\n"
    df_csv, msg_csv = _import_from_excel_or_csv(_FakeCSV(csv_bytes, "hdfc_oct.csv"))
    assert df_csv is not None and len(df_csv) == 2, msg_csv
    assert df_csv["date"].tolist() == ["2026-10-12", "2026-10-05"]

    # 4. DB insert + inline update preserve Oct 12 2026 across DD/MM/YYYY and ISO strings
    cnt = insert_expenses(
        [{"date": "12/10/2026", "category": "Dining & Swiggy/Zomato", "description": "Oct 12 Test", "amount": 555.0}],
        source="DMY Test",
        username="admin",
        visibility="Family",
        family_id=1,
    )
    assert cnt == 1
    df_db = get_expenses_df(fy="FY 2026-27", username="admin", view_mode="All", family_id=1)
    row = df_db[df_db["description"] == "Oct 12 Test"].iloc[0]
    assert pd.to_datetime(row["expense_date"]).date() == expected

    # Update using DD/MM/YYYY string '03/11/2026' -> must be Nov 3 2026 (NOT Mar 11 2026)
    upd_df = pd.DataFrame([{
        "id": int(row["id"]),
        "expense_date": "03/11/2026",
        "category": "Dining & Swiggy/Zomato",
        "description": "Oct 12 Test",
        "amount": 555.0,
        "visibility": "Family",
        "transaction_type": "Expense",
    }])
    assert update_expenses_df(upd_df) == 1
    df_db2 = get_expenses_df(fy="FY 2026-27", username="admin", view_mode="All", family_id=1)
    row2 = df_db2[df_db2["id"] == int(row["id"])].iloc[0]
    assert pd.to_datetime(row2["expense_date"]).date() == _dt.date(2026, 11, 3)

    print("✅ Indian DD/MM/YYYY date parsing & transaction round-trip test passed.")


def test_live_price_cron_sync_and_alerts():
    import datetime as _dt
    import live_market_tracker as lmt
    from scripts.sync_prices_job import run_scheduled_price_sync
    from database import (
        batch_insert_investments,
        create_user,
        get_recent_price_sync_runs,
        get_user_investments_df,
        get_user_price_sync_prefs,
        save_holding_ticker,
        update_user_price_sync_prefs,
        update_user_profile,
        was_price_alert_sent_today,
    )

    init_db()

    # 1. Pure AMFI NAVAll.txt parsing (verifies splitlines fix + ISIN/code/date extraction)
    sample_amfi = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n"
        "Open Ended Schemes(Equity Scheme - Flexi Cap Fund)\n"
        "122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;88.50;04-Dec-2026\n"
        "120503;INF846K01DP8;-;Axis ELSS Tax Saver Fund - Direct Plan - Growth;104.20;04-Dec-2026\n"
    )
    catalog = lmt.parse_amfi_nav_text(sample_amfi)
    assert "INF879O01027" in catalog["by_isin"]
    assert catalog["by_isin"]["INF879O01027"]["nav"] == 88.50
    assert catalog["by_isin"]["INF879O01027"]["as_of"] == "2026-12-04"

    # 2. Per-user sync frequency & alert frequency scheduling logic
    now_utc = _dt.datetime(2026, 12, 4, 10, 30, 0)  # Friday 16:00 IST
    assert lmt.is_user_sync_due("off", None, now_utc=now_utc, asset_kind="stocks") is False
    assert lmt.is_user_sync_due("30m", now_utc - _dt.timedelta(minutes=10), now_utc=now_utc, asset_kind="stocks") is False
    assert lmt.is_user_sync_due("30m", now_utc - _dt.timedelta(minutes=30), now_utc=now_utc, asset_kind="stocks") is True
    assert lmt.is_user_sync_due("hourly", now_utc - _dt.timedelta(minutes=40), now_utc=now_utc, asset_kind="stocks") is False
    assert lmt.is_user_sync_due("hourly", now_utc - _dt.timedelta(minutes=60), now_utc=now_utc, asset_kind="stocks") is True
    assert lmt.is_user_sync_due("nightly", now_utc - _dt.timedelta(hours=12), now_utc=now_utc, asset_kind="mf") is True
    assert lmt.is_alert_email_due("off", None, now_utc=now_utc, alerts_count=2) is False
    assert lmt.is_alert_email_due("immediate", None, now_utc=now_utc, alerts_count=1) is True
    assert lmt.is_alert_email_due("daily", None, now_utc=now_utc, alerts_count=1) is True
    assert lmt.is_alert_email_due("weekly", None, now_utc=now_utc, alerts_count=1) is True  # Friday 16:00 IST

    # 3. User preference persistence + headless cron run with mocked AMFI, yfinance, and SMTP
    create_user("cron_investor", "pass1234", "Cron Investor", role="Member", family_id=1)
    assert update_user_profile("cron_investor", {"email": "cron.investor@example.com"}) is True
    assert update_user_price_sync_prefs("cron_investor", stock_sync_freq="30m", mf_sync_freq="nightly", alert_email_freq="immediate") is True
    prefs = get_user_price_sync_prefs("cron_investor")
    assert prefs["stock_sync_freq"] == "30m" and prefs["mf_sync_freq"] == "nightly" and prefs["alert_email_freq"] == "immediate"

    batch_insert_investments([
        # MF matched by exact ISIN, crosses +20% target profit!
        {
            "name_or_symbol": "PPFAS Flexi Cap",
            "type": "Mutual Funds",
            "platform": "Coin",
            "amount": 100000.0,
            "current_value": 110000.0,
            "units": 1500.0,
            "avg_buy_price": 66.67,
            "isin": "INF879O01027",
            "target_profit_pct": 20.0,
        },
        # Stock matched via NSE alias 'HDFC Bank' -> HDFCBANK.NS, breaches -10% stop-loss!
        {
            "name_or_symbol": "HDFC Bank",
            "type": "Equity",
            "platform": "Zerodha",
            "amount": 100000.0,
            "current_value": 95000.0,
            "units": 50.0,
            "avg_buy_price": 2000.0,
            "stop_loss_pct": -10.0,
        },
        # Manual Fixed Deposit -> MUST remain completely untouched
        {
            "name_or_symbol": "SBI FD 2027",
            "type": "Deposits",
            "platform": "SBI",
            "amount": 50000.0,
            "current_value": 53500.0,
            "units": 0.0,
        },
        # Unmatched mystery stock -> flagged 'Needs Ticker'
        {
            "name_or_symbol": "MYSTERYUNLISTEDCO",
            "type": "Equity",
            "platform": "Zerodha",
            "amount": 10000.0,
            "current_value": 10000.0,
            "units": 10.0,
        },
    ], username="cron_investor", family_id=1)

    def _mock_stock_fetcher(tickers):
        out = {}
        if "HDFCBANK.NS" in tickers:
            out["HDFCBANK.NS"] = {
                "ticker": "HDFCBANK.NS",
                "price": 1700.0,       # 50 * 1700 = 85,000 (-15% return -> stop loss hit!)
                "prev_close": 1750.0,  # 1D change = -2,500
                "as_of": "2026-12-04",
                "source": "NSE",
            }
        return out

    sent_emails = []
    def _mock_email_sender(to_email, full_name, alerts, digest_label):
        sent_emails.append({"to": to_email, "alerts": alerts, "label": digest_label})
        return True

    res1 = run_scheduled_price_sync(
        mode="all",
        force=False,
        dry_run=False,
        now_utc=now_utc,
        amfi_catalog=catalog,
        stock_fetcher=_mock_stock_fetcher,
        email_sender=_mock_email_sender,
    )
    assert res1["status"] == "success"
    assert res1["updated"] >= 2
    assert res1["unmatched"] >= 1
    assert res1["alerts_sent"] == 2
    assert len(sent_emails) == 1 and sent_emails[0]["to"] == "cron.investor@example.com"

    # Verify DB values updated accurately & FD untouched
    inv_df = get_user_investments_df(username="cron_investor", family_id=1)
    ppfas = inv_df[inv_df["isin"] == "INF879O01027"].iloc[0]
    assert float(ppfas["current_value"]) == 132750.0  # 1500 * 88.50
    assert ppfas["price_source"] == "AMFI" and ppfas["ticker_symbol"] == "122639"

    hdfc = inv_df[inv_df["description"] == "HDFC Bank"].iloc[0]
    assert float(hdfc["current_value"]) == 85000.0    # 50 * 1700
    assert float(hdfc["day_change_val"]) == -2500.0   # 50 * (1700 - 1750)
    assert hdfc["ticker_symbol"] == "HDFCBANK.NS" and hdfc["price_source"] == "NSE"

    fd = inv_df[inv_df["description"] == "SBI FD 2027"].iloc[0]
    assert float(fd["current_value"]) == 53500.0      # untouched!

    myst = inv_df[inv_df["description"] == "MYSTERYUNLISTEDCO"].iloc[0]
    assert save_holding_ticker(int(myst["id"]), "TCS.NS") is True

    # Alert deduplication: running again same day with force=True must NOT resend duplicate immediate alerts!
    assert was_price_alert_sent_today("cron_investor", int(hdfc["id"]), "stop_loss") is True
    sent_emails.clear()
    res2 = run_scheduled_price_sync(
        mode="all",
        force=True,
        dry_run=False,
        now_utc=now_utc + _dt.timedelta(minutes=35),
        amfi_catalog=catalog,
        stock_fetcher=_mock_stock_fetcher,
        email_sender=_mock_email_sender,
    )
    assert res2["alerts_sent"] == 0 and len(sent_emails) == 0

    # Sync monitor audit log recorded both runs
    runs_df = get_recent_price_sync_runs(limit=10)
    assert len(runs_df) >= 2

    # 4. ICICI Direct 6-letter broker codes resolve cleanly to official NSE symbols
    assert lmt.resolve_stock_ticker_candidates({"description": "HDFBAN"}) == ["HDFCBANK.NS"]
    assert lmt.resolve_stock_ticker_candidates({"description": "RELIND"}) == ["RELIANCE.NS"]
    assert lmt.resolve_stock_ticker_candidates({"description": "ANARAT"}) == ["ANANDRATHI.NS"]
    assert lmt.resolve_stock_ticker_candidates({"description": "STABAN"}) == ["SBIN.NS"]
    assert lmt.resolve_stock_ticker_candidates({"description": "LARTOU"}) == ["LT.NS"]
    assert lmt.resolve_stock_ticker_candidates({"description": "ICI150"}) == ["MIDCAPIETF.NS"]
    assert lmt.resolve_stock_ticker_candidates({"description": "MOTNAS"}) == ["MON100.NS"]

    # 5. Safe handling of NaN family_id (legacy NULL rows must never crash cron)
    assert lmt._safe_int(float("nan"), 1) == 1
    assert lmt._safe_int(None, 1) == 1
    assert lmt._safe_float(float("nan"), 0.0) == 0.0
    from database import get_connection as _get_conn
    _conn_nan = _get_conn()
    _conn_nan.execute("UPDATE investments SET family_id = NULL WHERE id = ?", (int(hdfc["id"]),))
    _conn_nan.commit()
    _conn_nan.close()
    res3 = run_scheduled_price_sync(
        mode="stocks",
        force=True,
        dry_run=False,
        now_utc=now_utc + _dt.timedelta(minutes=70),
        stock_fetcher=_mock_stock_fetcher,
        email_sender=_mock_email_sender,
    )
    assert res3["status"] == "success" and res3["updated"] >= 1

    print("✅ Live price cron sync (AMFI ISIN + NSE yfinance + user cadence + deduplicated alert emails) test passed.")


def test_email_wealth_analyzer_and_cache():
    import datetime as _dt
    import email_wealth_analyzer as ewa
    import imap_sync
    from database import (
        create_user,
        get_latest_email_wealth_report,
        save_email_wealth_report,
    )

    init_db()

    # 1. Server-side Gmail X-GM-RAW query builder across periods, scopes & wealth agencies
    q_3y = imap_sync.build_gmail_investment_query("3y", "all")
    assert "newer_than:3y" in q_3y and "camsonline" in q_3y and "zerodha" in q_3y
    assert "from:rathi.com" in q_3y and "anandrathi" in q_3y and "from:icicipruamc.com" in q_3y and "nuvama" in q_3y
    # Ensure X-GM-RAW queries contain zero embedded double quotes (prevents imaplib BAD syntax errors)
    for gq in imap_sync.build_gmail_investment_queries("3y", "all"):
        assert '"' not in gq, f"Embedded quote in X-GM-RAW query: {gq}"
    q_mf = imap_sync.build_gmail_investment_query("5y", "mf_cas")
    assert "newer_than:5y" in q_mf and "kfintech" in q_mf and "from:rathi.com" in q_mf
    q_all = imap_sync.build_gmail_investment_query("all", "dividends_bonds")
    assert "newer_than:" not in q_all and "dividend" in q_all
    q_custom = imap_sync.build_gmail_investment_queries("3y", "all", custom_agencies="rathi.com, ICICI")
    assert len(q_custom) == 1 and "from:rathi.com" in q_custom[0] and "from:icicidirect.com" in q_custom[0] and '"' not in q_custom[0]

    # Excel workbook conversion helper for Gemini REST API (e.g. Anand Rathi .xlsx reports)
    import io as _io, statement_parser as _sp
    _buf = _io.BytesIO()
    pd.DataFrame([{"Scheme": "Anand Rathi MLD Series 1", "Invested": 500000, "Current Value": 612000}]).to_excel(_buf, index=False, sheet_name="Portfolio")
    _txt = _sp._convert_excel_bytes_to_text(_buf.getvalue(), "AnandRathi_Portfolio.xlsx").decode("utf-8")
    assert "Anand Rathi MLD Series 1" in _txt and "612000" in _txt

    # Classifier recognizes Anand Rathi (@rathi.com — even casual RM subjects!), ICICI Wealth/Pru, Nuvama, 360 ONE
    assert imap_sync.classify_financial_email("wealth@rathi.com", "Monthly Portfolio Review & MLD Valuation") == "investment"
    assert imap_sync.classify_financial_email("rm.advisor@rathi.com", "Hi Rovin - updated Oct 2026 sheet") == "investment"
    assert imap_sync.classify_financial_email("promo@rathi.com", "Webinar: Market Outlook 2026") is None
    assert imap_sync.classify_financial_email("alerts@icicipruamc.com", "Account Statement - Folio 12345") == "investment"
    assert imap_sync.classify_financial_email("rm@icicisecurities.com", "Quarterly Wealth Report & XIRR") == "investment"
    assert imap_sync.classify_financial_email("clientdesk@nuvama.com", "PMS Performance Report Q3") == "investment"
    assert imap_sync.classify_financial_email("reports@360.one", "Family Portfolio Summary") == "investment"

    # Evenly spaced historical sampler preserves chronological spread
    sample_ids = [str(i).encode() for i in range(1, 201)]
    picked = imap_sync._select_evenly_spaced_ids(sample_ids, 40)
    assert len(picked) == 40
    assert picked[-1] == b"200" and picked[0] == b"1"

    # 2. XIRR calculation sanity check (~20% annual growth on 1L -> 1.2L over 1 year)
    xirr = ewa.compute_xirr([
        (_dt.date(2025, 12, 1), -100000.0),
        (_dt.date(2026, 12, 1), 120000.0),
    ])
    assert xirr is not None and 19.0 <= xirr <= 21.0, f"Unexpected XIRR: {xirr}"

    # 3. End-to-end multi-year wealth aggregation (SIPs + periodic CAS snapshots + dividends + NSE/Broker dedup)
    extracted = [
        {"name_or_symbol": "Parag Parikh Flexi Cap Direct Growth", "type": "Mutual Funds", "platform": "CAMS", "record_kind": "trade", "action": "SIP", "trade_date": "2024-06-10", "isin": "INF879O01027", "amount": 50000.0, "units": 700.0},
        {"name_or_symbol": "Parag Parikh Flexi Cap Direct Growth", "type": "Mutual Funds", "platform": "CAMS", "record_kind": "trade", "action": "SIP", "trade_date": "2025-06-10", "isin": "INF879O01027", "amount": 50000.0, "units": 625.0},
        {"name_or_symbol": "Parag Parikh Flexi Cap Direct Growth", "type": "Mutual Funds", "platform": "CAMS", "record_kind": "snapshot", "action": "HOLD", "trade_date": "2025-12-01", "isin": "INF879O01027", "amount": 100000.0, "current_value": 118000.0, "units": 1325.0},
        {"name_or_symbol": "Parag Parikh Flexi Cap Direct Growth", "type": "Mutual Funds", "platform": "CAMS", "record_kind": "snapshot", "action": "HOLD", "trade_date": "2026-12-01", "isin": "INF879O01027", "amount": 100000.0, "current_value": 138000.0, "units": 1325.0},
        # Exchange + Broker duplicate trade on same day -> must deduplicate!
        {"name_or_symbol": "TCS", "type": "Equity", "platform": "NSE", "record_kind": "trade", "action": "BUY", "trade_date": "2025-08-15", "amount": 40000.0, "units": 10.0},
        {"name_or_symbol": "TCS Ltd", "type": "Equity", "platform": "Zerodha", "record_kind": "trade", "action": "BUY", "trade_date": "2025-08-15", "isin": "INE467B01029", "amount": 40000.0, "units": 10.0},
        # Dividend payout
        {"name_or_symbol": "TCS Ltd", "type": "Equity", "platform": "Zerodha", "record_kind": "dividend", "action": "DIVIDEND", "trade_date": "2026-02-20", "isin": "INE467B01029", "amount": 2500.0},
    ]

    report = ewa.build_email_wealth_summary(
        extracted,
        period_key="3y",
        period_label="Last 3 Years",
        focus_scope="All Investments",
        emails_scanned=24,
        auto_unlocked_pdfs=4,
    )
    k = report["kpis"]
    assert k["total_invested"] == 140000.0, k
    assert k["latest_value"] == 178000.0, k
    assert k["net_growth"] == 38000.0, k
    assert k["total_dividends"] == 2500.0, k
    assert k["sip_count"] == 2, k
    assert k["xirr_pct"] is not None and k["xirr_pct"] > 0
    assert len(report["timeline"]) >= 4
    assert len(report["fy_summary"]) >= 2
    assert "Parag Parikh Flexi Cap" in report["narrative"]

    # 4. DB persistence round-trip for cached Email Wealth report
    create_user("ew_tester", "pass1234", "EW Tester", role="Member", family_id=1)
    assert save_email_wealth_report("ew_tester", 1, "3y", "all", report, emails_scanned=24, items_found=report["items_found"]) is True
    loaded = get_latest_email_wealth_report("ew_tester")
    assert loaded is not None
    assert loaded["kpis"]["latest_value"] == 178000.0
    assert loaded["emails_scanned"] == 24

    print("✅ Email Wealth multi-year Gmail analyzer, XIRR & Turso report cache test passed.")


if __name__ == "__main__":
    try:
        test_strict_uploaded_date_enforcement()
        test_user_auth_and_management()
        test_private_vs_family_visibility_scoping()
        test_inline_database_update()
        test_ml_auto_categorization()
        test_period_surge_analytics()
        test_smart_suggested_budgets()
        test_investment_planner()
        test_active_holdings_tracker()
        test_statement_ingestion_and_segments()
        test_multi_family_data_isolation()
        test_duplicate_detection()
        test_income_source_crud()
        test_free_text_retirement_milestones_and_override()
        test_cost_of_living_variations_and_bullet_prefix_isolation()
        test_mutual_exclusive_expense_sources()
        test_option_b_full_resolution()
        test_retire_at_55_statement_parsing()
        test_friendly_gemini_errors()
        test_academy_fallback()
        test_algo_advisor()
        test_auto_calculate_age_and_lock_dob()
        test_interactive_db_log_column_safeguards()
        test_financial_health_report_and_customization()
        test_turso_error_fallback_resilience()
        test_monthly_view_and_transaction_type_handling()
        test_mobile_ux_modules_and_reports_engine()
        test_onboarding_state_and_navigation_guides()
        test_email_investment_sync_and_reconciliation()
        test_auto_pdf_password_resolver()
        test_closed_beta_readiness()
        test_biometric_oidc_auth_and_linking()
        test_indian_dmy_date_parsing_and_transactions()
        test_live_price_cron_sync_and_alerts()
        test_email_wealth_analyzer_and_cache()
        print("🎉 All test suite assertions passed successfully!")
    finally:
        if os.path.exists(database.DB_PATH):
            os.unlink(database.DB_PATH)


