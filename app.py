from flask import Flask, render_template, request, redirect, url_for, make_response
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
from sqlalchemy import func, case
import pdfkit 

# --- CONFIGURATIE VOOR PDFKIT ---
# Controleer of dit pad klopt. Pas aan indien nodig!
PDFKIT_PATH = 'C:/Program Files/wkhtmltopdf/bin/wkhtmltopdf.exe' 
# --- EINDE CONFIGURATIE ---


# --- Applicatie Configuratie ---
app = Flask(__name__)
# Gebruik een SQLite databasebestand in de projectmap
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///registratie.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# --- Jinja Filter voor Datumnotatie ---
@app.template_filter('date_format')
def format_date(date):
    """Formatteert een datumobject veilig naar YYYY-MM-DD."""
    if date:
        if hasattr(date, 'strftime'):
            return date.strftime('%Y-%m-%d')
        return str(date) 
    return 'Onbekend'

# --- Lijsten voor Formulier Selecties ---
REFRIGERANTS = ['R410A', 'R407C', 'R32', 'R134a', 'R404A', 'R448A', 'Anders']
# AANGEPAST: Warmtepomp toegevoegd
INSTALLATION_TYPES = ['Commerciële Koeling', 'Transportkoeling', 'Industriële Koeling', 'Stationaire Airco’s', 'Warmtepomp', 'Anders'] 
ACTION_TYPES = ['Inkoop', 'Voorraad op 1 Januari', 'Gewogen voorraad op 31 December']


# --- Database Modellen (Structuren) ---

class KoudemiddelHandeling(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    installation_id = db.Column(db.String(100), nullable=False)
    refrigerant_type = db.Column(db.String(50), nullable=False)
    
    # NIEUWE KOLOMMEN:
    nominal_charge_kg = db.Column(db.Float, nullable=True) # Nominale Vulling
    installation_type = db.Column(db.String(100), nullable=True) # Type Installatie
    
    quantity_kg = db.Column(db.Float, nullable=False)
    handling_date = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    reason = db.Column(db.String(100), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)

class VoorraadMutatie(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    refrigerant_type = db.Column(db.String(50), nullable=False)
    action_type = db.Column(db.String(50), nullable=False)
    quantity_kg = db.Column(db.Float, nullable=False)
    date = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    year_for_balance = db.Column(db.Integer, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)


# --- Database Initialisatie ---
with app.app_context():
    db.create_all()


# --- HULPFUNCTIE VOOR BALANSBEREKENING ---
def calculate_balance_data():
    """Hulpfunctie om de complexe balansberekening te kapselen."""
    
    balans_query = db.session.query(
        KoudemiddelHandeling.refrigerant_type,
        func.sum(case((KoudemiddelHandeling.quantity_kg > 0, KoudemiddelHandeling.quantity_kg), else_=0)).label('totaal_bijvullen'),
        func.sum(case((KoudemiddelHandeling.quantity_kg < 0, KoudemiddelHandeling.quantity_kg), else_=0)).label('totaal_terugwinnen'),
        func.sum(case((KoudemiddelHandeling.reason == 'Nieuwbouw', KoudemiddelHandeling.quantity_kg), else_=0)).label('bijvullen_nieuwbouw'),
        func.sum(case((KoudemiddelHandeling.reason == 'Lekkage', KoudemiddelHandeling.quantity_kg), else_=0)).label('bijvullen_lekkage'),
        func.sum(case((KoudemiddelHandeling.reason == 'Retrofit', KoudemiddelHandeling.quantity_kg), else_=0)).label('bijvullen_retrofit'),
        func.sum(case((KoudemiddelHandeling.reason == 'Onderhoud', KoudemiddelHandeling.quantity_kg), else_=0)).label('bijvullen_onderhoud'),
    ).group_by(KoudemiddelHandeling.refrigerant_type).all()
    
    current_year = datetime.now().year
    voorraad_data = VoorraadMutatie.query.filter(VoorraadMutatie.year_for_balance == current_year).all()
    
    balans_compleet = {}
    
    for row in balans_query:
        totaal_terugwinnen_pos = abs(row.totaal_terugwinnen) 
        
        balans_compleet[row.refrigerant_type] = {
            'totaal_bijvullen': row.totaal_bijvullen,
            'totaal_terugwinnen': totaal_terugwinnen_pos,
            'bijvullen_nieuwbouw': row.bijvullen_nieuwbouw,
            'bijvullen_lekkage': row.bijvullen_lekkage,
            'inkoop': 0.0,
            'voorraad_jan_1': 0.0,
            'gewogen_dec_31': 0.0,
            'bijvullen_retrofit': row.bijvullen_retrofit,
            'bijvullen_onderhoud': row.bijvullen_onderhoud,
            'totaal_afgevoerd_vernietiging': 0.0, 
            'current_year': current_year,
        }
    
    all_refrigerants_in_data = set(balans_compleet.keys()) | set(m.refrigerant_type for m in voorraad_data)
    all_refrigerants_for_report = sorted(list(set(REFRIGERANTS) | all_refrigerants_in_data))
    
    for km in all_refrigerants_for_report:
        if km not in balans_compleet:
             balans_compleet[km] = {
                'totaal_bijvullen': 0.0, 'totaal_terugwinnen': 0.0, 'bijvullen_nieuwbouw': 0.0, 
                'bijvullen_lekkage': 0.0, 'inkoop': 0.0, 'voorraad_jan_1': 0.0, 
                'gewogen_dec_31': 0.0, 'bijvullen_retrofit': 0.0, 'bijvullen_onderhoud': 0.0, 
                'berekende_voorraad': 0.0, 'verschil': 0.0, 
                'totaal_afgevoerd_vernietiging': 0.0, 
                'current_year': current_year 
            }
            
    for mutatie in voorraad_data:
        koudemiddel = mutatie.refrigerant_type
        if mutatie.action_type == 'Inkoop':
            balans_compleet[koudemiddel]['inkoop'] += mutatie.quantity_kg
        elif mutatie.action_type == 'Voorraad op 1 Januari':
            balans_compleet[koudemiddel]['voorraad_jan_1'] = mutatie.quantity_kg
        elif mutatie.action_type == 'Gewogen voorraad op 31 December':
            balans_compleet[koudemiddel]['gewogen_dec_31'] = mutatie.quantity_kg
            
    for koudemiddel, data in balans_compleet.items():
        data['totaal_afgevoerd_vernietiging'] = data['totaal_terugwinnen'] 
        berekende_voorraad = (data['voorraad_jan_1'] + data['inkoop']) - data['totaal_bijvullen'] 
        data['berekende_voorraad'] = berekende_voorraad
        data['verschil'] = data['gewogen_dec_31'] - berekende_voorraad
        
    return balans_compleet


# --- ROUTES ---

@app.route('/')
def index():
    handelingen = KoudemiddelHandeling.query.order_by(KoudemiddelHandeling.handling_date.desc()).limit(10).all()
    mutaties = VoorraadMutatie.query.order_by(VoorraadMutatie.date.desc()).limit(5).all()
    return render_template('index.html', handelingen=handelingen, mutaties=mutaties)

@app.route('/handeling/toevoegen', methods=['GET', 'POST'])
def handeling_toevoegen():
    if request.method == 'POST':
        form = request.form
        installation_id = form.get('installation_id')
        
        # Ophalen van nominale vulling en type installatie
        installation_type = form.get('installation_type')
        
        # Veilige type conversie
        nominal_charge_str = form.get('nominal_charge_kg')
        nominal_charge_kg = 0.0
        if nominal_charge_str is not None and nominal_charge_str != '':
            try:
                nominal_charge_kg = float(nominal_charge_str)
            except ValueError:
                nominal_charge_kg = 0.0
        
        refrigerant_type = form.get('refrigerant_type')
        quantity_kg = float(form.get('quantity_kg'))
        handling_date = datetime.strptime(form.get('handling_date'), '%Y-%m-%d').date()
        transaction_type = form.get('transaction_type')
        reason = form.get('reason')
        
        if transaction_type == 'Terugwinnen':
            quantity_kg = -abs(quantity_kg)
        else:
            quantity_kg = abs(quantity_kg)

        nieuwe_handeling = KoudemiddelHandeling(
            installation_id=installation_id,
            refrigerant_type=refrigerant_type,
            
            # Velden toevoegen
            installation_type=installation_type, 
            nominal_charge_kg=nominal_charge_kg,
            
            quantity_kg=quantity_kg,
            handling_date=handling_date,
            reason=reason
        )
        
        try:
            db.session.add(nieuwe_handeling)
            db.session.commit()
            return redirect(url_for('index'))
        except Exception as e:
            return f"Er is een fout opgetreden: {e}"

    today_str = datetime.now().strftime('%Y-%m-%d')
    redenen = ['Nieuwbouw', 'Lekkage', 'Retrofit', 'Onderhoud', 'Ontmanteling']
    
    return render_template('handeling_toevoegen.html', 
                           redenen=redenen, 
                           today=today_str, 
                           refrigerants=REFRIGERANTS,
                           install_types=INSTALLATION_TYPES) 

@app.route('/voorraad/toevoegen', methods=['GET', 'POST'])
def voorraad_toevoegen():
    if request.method == 'POST':
        form = request.form
        refrigerant_type = form.get('refrigerant_type')
        action_type = form.get('action_type')
        quantity_kg = float(form.get('quantity_kg'))
        date = datetime.strptime(form.get('date'), '%Y-%m-%d').date()
        year = int(form.get('year'))

        nieuwe_mutatie = VoorraadMutatie(
            refrigerant_type=refrigerant_type,
            action_type=action_type,
            quantity_kg=quantity_kg,
            date=date,
            year_for_balance=year
        )

        try:
            db.session.add(nieuwe_mutatie)
            db.session.commit()
            return redirect(url_for('index'))
        except Exception as e:
            return f"Er is een fout opgetreden: {e}"

    today_str = datetime.now().strftime('%Y-%m-%d')
    current_year = datetime.now().year
    return render_template('voorraad_toevoegen.html', action_types=ACTION_TYPES, today=today_str, current_year=current_year, refrigerants=REFRIGERANTS)


@app.route('/voorraad/mutatie/bewerken/<int:mutatie_id>', methods=['GET', 'POST'])
def voorraad_mutatie_bewerken(mutatie_id):
    """Bewerkt een specifieke voorraadmutatie op ID."""
    mutatie = VoorraadMutatie.query.get_or_404(mutatie_id)
    
    if request.method == 'POST':
        form = request.form
        mutatie.refrigerant_type = form.get('refrigerant_type')
        mutatie.action_type = form.get('action_type')
        mutatie.quantity_kg = float(form.get('quantity_kg'))
        mutatie.date = datetime.strptime(form.get('date'), '%Y-%m-%d').date()
        mutatie.year_for_balance = int(form.get('year'))
        mutatie.timestamp = datetime.utcnow()

        try:
            db.session.commit()
            return redirect(url_for('overzicht_handelingen'))
        except Exception as e:
            return f"Er is een fout opgetreden tijdens het bijwerken van de mutatie: {e}"

    return render_template('voorraad_bewerken.html', 
                           mutatie=mutatie, 
                           action_types=ACTION_TYPES, 
                           refrigerants=REFRIGERANTS)


@app.route('/voorraad/verwijderen/<int:mutatie_id>', methods=['POST'])
def voorraad_verwijderen(mutatie_id):
    """Verwijder een specifieke voorraadmutatie op ID."""
    mutatie = VoorraadMutatie.query.get_or_404(mutatie_id)
    
    try:
        db.session.delete(mutatie)
        db.session.commit()
        return redirect(url_for('overzicht_handelingen'))
    except:
        return 'Er is een fout opgetreden tijdens het verwijderen van de voorraadmutatie.'


@app.route('/voorraad/bewerken/<string:refrigerant_type>/<int:year>', methods=['GET', 'POST'])
def voorraad_bewerken(refrigerant_type, year): 
    """Behoudt de snelle update voor de 'Gewogen voorraad op 31 December' vanuit de balanstabel."""
    action_type_weeg = 'Gewogen voorraad op 31 December'
    
    mutatie = VoorraadMutatie.query.filter(
        VoorraadMutatie.refrigerant_type == refrigerant_type,
        VoorraadMutatie.year_for_balance == year,
        VoorraadMutatie.action_type == action_type_weeg
    ).first()

    if request.method == 'POST':
        form = request.form
        quantity_kg = float(form.get('quantity_kg'))
        date = datetime.strptime(form.get('date'), '%Y-%m-%d').date() 

        if mutatie:
            mutatie.quantity_kg = quantity_kg
            mutatie.date = date
        else:
            # Als er nog geen mutatie bestaat voor Dec 31, maak deze dan aan.
            nieuwe_mutatie = VoorraadMutatie(
                refrigerant_type=refrigerant_type,
                action_type=action_type_weeg,
                quantity_kg=quantity_kg,
                date=date,
                year_for_balance=year
            )
            db.session.add(nieuwe_mutatie)

        try:
            db.session.commit()
            return redirect(url_for('overzicht_handelingen')) 
        except Exception as e:
            return f"Er is een fout opgetreden: {e}"

    return redirect(url_for('overzicht_handelingen'))


@app.route('/handeling/bewerken/<int:handeling_id>', methods=['GET', 'POST'])
def handeling_bewerken(handeling_id):
    handeling = KoudemiddelHandeling.query.get_or_404(handeling_id)
    redenen = ['Nieuwbouw', 'Lekkage', 'Retrofit', 'Onderhoud', 'Ontmanteling']
    
    if request.method == 'POST':
        form = request.form
        
        handeling.installation_id = form.get('installation_id')
        handeling.refrigerant_type = form.get('refrigerant_type')
        
        # AANGEPAST: Veilige Type Conversie voor nominal_charge_kg
        nominal_charge_str = form.get('nominal_charge_kg')
        if nominal_charge_str is None or nominal_charge_str == '':
            handeling.nominal_charge_kg = 0.0
        else:
            try:
                handeling.nominal_charge_kg = float(nominal_charge_str)
            except ValueError:
                handeling.nominal_charge_kg = 0.0
                
        handeling.installation_type = form.get('installation_type') or 'Onbekend'
        
        quantity_kg_input = float(form.get('quantity_kg_abs'))
        transaction_type = form.get('transaction_type')
        
        if transaction_type == 'Terugwinnen':
            handeling.quantity_kg = -abs(quantity_kg_input)
        else:
            handeling.quantity_kg = abs(quantity_kg_input)
            
        handeling.handling_date = datetime.strptime(form.get('handling_date'), '%Y-%m-%d').date()
        handeling.reason = form.get('reason')
        handeling.timestamp = datetime.utcnow()
        
        try:
            db.session.commit()
            return redirect(url_for('overzicht_handelingen'))
        except:
            return 'Er is een fout opgetreden tijdens het bijwerken.'

    initial_quantity = abs(handeling.quantity_kg)
    initial_transaction_type = 'Terugwinnen' if handeling.quantity_kg < 0 else 'Bijvullen'
    
    return render_template('bewerken.html', 
                           handeling=handeling, 
                           redenen=redenen, 
                           initial_quantity=initial_quantity,
                           initial_transaction_type=initial_transaction_type,
                           refrigerants=REFRIGERANTS,
                           install_types=INSTALLATION_TYPES) 

@app.route('/handeling/verwijderen/<int:handeling_id>', methods=['POST'])
def handeling_verwijderen(handeling_id):
    handeling = KoudemiddelHandeling.query.get_or_404(handeling_id)
    
    try:
        db.session.delete(handeling)
        db.session.commit()
        return redirect(url_for('overzicht_handelingen'))
    except:
        return 'Er is een fout opgetreden tijdens het verwijderen.'


@app.route('/overzicht')
def overzicht_handelingen():
    handelingen = KoudemiddelHandeling.query.order_by(KoudemiddelHandeling.handling_date.desc()).all()
    balans_compleet = calculate_balance_data()
    voorraad_mutaties = VoorraadMutatie.query.order_by(VoorraadMutatie.date.desc()).all()
    return render_template('overzicht.html', 
                           handelingen=handelingen, 
                           balans_compleet=balans_compleet,
                           voorraad_mutaties=voorraad_mutaties)


@app.route('/export/balans')
def export_balans():
    balans_compleet = calculate_balance_data()
    
    CSV_HEADER = "Koudemiddel,Voorraad 1 Jan (kg),Totaal Inkoop (kg),Totaal Teruggewonnen (kg),Totaal Bijgevuld (kg),Totaal Afgevoerd Vern. (kg),Berekende Voorraad 31 Dec (kg),Gewogen Voorraad 31 Dec (kg),Verschil (kg),Bijvullen Nieuwbouw,Bijvullen Lekkage,Bijvullen Retrofit,Bijvullen Onderhoud,Aangeboden ter vernietiging\n"
    csv_output = CSV_HEADER
    
    for koudemiddel, data in balans_compleet.items():
        row = f"{koudemiddel},{data['voorraad_jan_1']:.2f},{data['inkoop']:.2f},{data['totaal_terugwinnen']:.2f},{data['totaal_bijvullen']:.2f},{data['totaal_afgevoerd_vernietiging']:.2f},{data['berekende_voorraad']:.2f},{data['gewogen_dec_31']:.2f},{data['verschil']:.2f},{data['bijvullen_nieuwbouw']:.2f},{data['bijvullen_lekkage']:.2f},{data['bijvullen_retrofit']:.2f},{data['bijvullen_onderhoud']:.2f},{data['totaal_afgevoerd_vernietiging']:.2f}\n"
        csv_output += row

    response = make_response(csv_output)
    response.headers["Content-Disposition"] = "attachment; filename=koudemiddelbalans_export.csv"
    response.headers["Content-type"] = "text/csv"
    return response

# PDF Generatie met pdfkit
@app.route('/export/pdf')
def export_pdf():
    # 1. Haal de data op
    balans_compleet = calculate_balance_data()
    handelingen = KoudemiddelHandeling.query.order_by(KoudemiddelHandeling.handling_date.desc()).all()
    voorraad_mutaties = VoorraadMutatie.query.order_by(VoorraadMutatie.date.desc()).all()
    
    # 2. Render de HTML met de data (GEBRUIK NU 'export_pdf.html')
    html_string = render_template('export_pdf.html',
                                  handelingen=handelingen, 
                                  balans_compleet=balans_compleet,
                                  voorraad_mutaties=voorraad_mutaties)

    # 3. Configureer en Genereer de PDF
    config = pdfkit.configuration(wkhtmltopdf=PDFKIT_PATH)
    
    try:
        pdf = pdfkit.from_string(html_string, False, configuration=config)
    except Exception as e:
        return f"Fout bij PDF generatie. Controleer of wkhtmltopdf.exe is geïnstalleerd en het pad ({PDFKIT_PATH}) correct is ingesteld in app.py. Fout: {e}", 500


    # 4. Retourneer de PDF als een download
    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = 'attachment; filename=Koudemiddel_Overzicht_en_Balans.pdf'
    return response


# --- Server Start ---
if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)